"""AI extraction & categorization service supporting both Gemini API and OpenAI (ChatGPT) API.

Supports multimodal inputs:
- Natural language text (Vietnamese & English, multi-item extraction)
- Voice / Audio recordings (Gemini native audio OR OpenAI Whisper + GPT)
- Receipt / Bank transfer images (Gemini Vision OR OpenAI GPT-4o Vision)
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from config import DEFAULT_CATEGORIES

APP_TZ = timezone(timedelta(hours=int(os.environ.get("FINAI_TZ_OFFSET", "7"))))


def _local_today_str() -> str:
    return datetime.now(APP_TZ).strftime("%Y-%m-%d")


class AIError(Exception):
    """Raised when an AI API call or response parsing fails."""


def build_system_prompt(
    today_str: str | None = None,
    currency: str = "VND",
    wallet_names: list[str] | None = None,
    default_wallet: str = "Ví cá nhân",
) -> str:
    today = today_str or _local_today_str()
    expense_cats = [c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "expense"]
    income_cats = [c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "income"]
    wallets = wallet_names or ["Ví cá nhân", "Ví gia đình"]
    def_w = default_wallet if default_wallet in wallets else wallets[0]

    return f"""Bạn là trợ lý kế toán cá nhân AI thông minh cho người dùng Việt Nam.
Hôm nay là ngày: {today}. Đơn vị tiền tệ mặc định: {currency}.

Nhiệm vụ của bạn là phân tích nội dung đầu vào (văn bản, giọng nói, hoặc ảnh hóa đơn/biên lai chuyển khoản) để bóc tách thành danh sách giao dịch thu/chi chính xác.

Quy tắc quan trọng:
1. Chỉ sử dụng danh mục thuộc danh sách chuẩn sau:
   - Danh mục CHI TIÊU (type = "expense"): {", ".join(expense_cats)}
   - Danh mục THU NHẬP (type = "income"): {", ".join(income_cats)}
2. Phân loại VÍ (trường "wallet"):
   - Danh sách ví hiện có: {", ".join(wallets)}
   - Nếu người dùng có nhắc đến tên ví/quỹ (VD: "ví gia đình", "quỹ gia đình", "tiền chung gia đình", "ví cá nhân", ...) -> chọn đúng tên ví khớp nhất trong danh sách trên.
   - Nếu người dùng KHÔNG nhắc đến ví nào -> dùng mặc định "{def_w}".
3. Chuyển đổi số tiền tiếng Việt chính xác thành số nguyên/số thực (không có dấu phẩy/chữ):
   - "50k", "50 nghìn", "50 ngàn" -> 50000
   - "1tr5", "1 triệu rưỡi", "1 củ rưỡi", "1.5tr" -> 1500000
   - "2 xị" -> 200000, "5 lít" -> 500000
   - Nếu hóa đơn ghi USD/ngoại tệ mà không quy đổi, giữ đúng số tiền gốc và ghi chú tiền tệ vào trường "note".
4. Xử lý thời gian tương đối dựa trên hôm nay ({today}):
   - "hôm qua" -> trừ 1 ngày, "hôm kia" -> trừ 2 ngày, không nêu ngày -> dùng {today}.
   - Với hóa đơn/ảnh chuyển khoản: ưu tiên ngày in trên hóa đơn/biên lai (định dạng YYYY-MM-DD).
5. Tách giao dịch hợp lý:
   - Nếu người dùng nói hoặc gõ nhiều khoản khác nhau (VD: "Ăn phở 55k, đổ xăng 100k, nhận lương 15tr") -> tách thành nhiều mục trong mảng "transactions".
   - Nếu là 1 ảnh hóa đơn siêu thị/nhà hàng/biên lai chuyển khoản -> tạo 1 giao dịch tổng với tổng số tiền thanh toán cuối cùng, ghi tên cửa hàng vào "merchant" và tóm tắt các món chính vào "note". (Chỉ tách nhiều giao dịch từ ảnh nếu người dùng yêu cầu rõ).
6. BẮT BUỘC trả về JSON hợp lệ theo đúng cấu trúc sau (không thêm markdown thừa ngoài JSON):
{{
  "transcript": "Nội dung đã nghe/đọc được từ giọng nói hoặc ảnh (để trống nếu là nhập văn bản thuần)",
  "summary": "Tóm tắt ngắn gọn bằng tiếng Việt về kết quả bóc tách",
  "transactions": [
    {{
      "date": "YYYY-MM-DD",
      "type": "expense" | "income",
      "amount": 55000,
      "category": "Tên danh mục khớp chính xác danh sách trên",
      "wallet": "{def_w}",
      "description": "Mô tả ngắn gọn rõ ràng (VD: Ăn sáng phở bò)",
      "merchant": "Tên cửa hàng/đối tác nếu có, không thì để chuỗi rỗng",
      "note": "Ghi chú thêm nếu có (VD: chi tiết món trên hóa đơn)",
      "confidence": 0.95
    }}
  ]
}}"""


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse JSON object from an LLM text response."""
    text = (raw_text or "").strip()
    if not text:
        raise AIError("AI trả về phản hồi rỗng.")

    # Strip ```json ... ``` fences if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: locate first { and last }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise AIError(f"Không thể đọc JSON từ phản hồi AI: {text[:240]}")


def sanitize_ai_result(
    parsed: dict[str, Any],
    source: str,
    provider: str,
    today_str: str | None = None,
    wallet_names: list[str] | None = None,
    default_wallet: str = "Ví cá nhân",
) -> dict[str, Any]:
    today = today_str or _local_today_str()
    valid_expense = {c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "expense"}
    valid_income = {c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "income"}
    wallets = wallet_names or ["Ví cá nhân", "Ví gia đình"]
    def_w = default_wallet if default_wallet in wallets else wallets[0]

    raw_txs = parsed.get("transactions")
    if not isinstance(raw_txs, list):
        raw_txs = []

    cleaned: list[dict[str, Any]] = []
    for item in raw_txs:
        if not isinstance(item, dict):
            continue
        tx_type = str(item.get("type") or "expense").lower().strip()
        if tx_type not in ("expense", "income"):
            tx_type = "expense"

        try:
            raw_amt = item.get("amount", 0)
            if isinstance(raw_amt, str):
                raw_amt = re.sub(r"[^\d.]", "", raw_amt)
            amount = abs(round(float(raw_amt or 0), 2))
        except (TypeError, ValueError):
            amount = 0.0

        category = str(item.get("category") or "").strip()
        valid_set = valid_income if tx_type == "income" else valid_expense
        if category not in valid_set:
            # Fuzzy fallback matching by lowercase substring
            matched = None
            cat_low = category.lower()
            for candidate in valid_set:
                if cat_low and (cat_low in candidate.lower() or candidate.lower() in cat_low):
                    matched = candidate
                    break
            category = matched or ("Thu nhập khác" if tx_type == "income" else "Chi tiêu khác")

        date_val = str(item.get("date") or today).strip()[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_val):
            date_val = today

        desc = str(item.get("description") or "").strip() or category
        merchant = str(item.get("merchant") or "").strip()
        note = str(item.get("note") or "").strip()

        raw_wallet = str(item.get("wallet") or "").strip()
        resolved_wallet = def_w
        if raw_wallet:
            if raw_wallet in wallets:
                resolved_wallet = raw_wallet
            else:
                rw_low = raw_wallet.lower()
                for w_cand in wallets:
                    if rw_low in w_cand.lower() or w_cand.lower() in rw_low:
                        resolved_wallet = w_cand
                        break

        try:
            conf = float(item.get("confidence", 0.9))
            conf = max(0.0, min(1.0, conf))
        except (TypeError, ValueError):
            conf = 0.9

        cleaned.append(
            {
                "date": date_val,
                "type": tx_type,
                "amount": amount,
                "category": category,
                "wallet": resolved_wallet,
                "description": desc,
                "merchant": merchant,
                "note": note,
                "source": source,
                "ai_provider": provider,
                "confidence": round(conf, 2),
            }
        )

    return {
        "provider": provider,
        "source": source,
        "transcript": str(parsed.get("transcript") or "").strip(),
        "summary": str(parsed.get("summary") or "").strip()
        or f"Đã nhận diện {len(cleaned)} giao dịch.",
        "transactions": cleaned,
    }


def _strip_data_url(b64_or_data_url: str, default_mime: str) -> tuple[str, str]:
    """Extract (mime_type, pure_base64) from either a data URL or raw base64 string."""
    val = (b64_or_data_url or "").strip()
    if val.startswith("data:") and "," in val:
        header, b64_part = val.split(",", 1)
        mime_match = re.match(r"^data:([^;]+)", header)
        mime = mime_match.group(1).strip() if mime_match else default_mime
        return mime, b64_part.strip()
    return default_mime, val


def _http_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 60) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        err_raw = e.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_raw)
            msg = (
                err_json.get("error", {}).get("message")
                if isinstance(err_json.get("error"), dict)
                else str(err_json)
            )
        except Exception:
            msg = err_raw[:350]
        raise AIError(f"Lỗi API (HTTP {e.code}): {msg}") from e
    except urllib.error.URLError as e:
        raise AIError(f"Lỗi kết nối mạng tới AI API: {e.reason}") from e


def _build_multipart_form(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
) -> tuple[bytes, str]:
    boundary = f"----FinAIBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{value}\r\n".encode("utf-8"))

    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))

    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _extension_for_audio_mime(mime: str) -> str:
    m = mime.lower().split(";")[0].strip()
    mapping = {
        "audio/webm": "webm",
        "audio/ogg": "ogg",
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/mp4": "m4a",
        "audio/x-m4a": "m4a",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/flac": "flac",
    }
    return mapping.get(m, "webm")


def _call_gemini(
    config: dict[str, Any],
    input_type: str,
    text: str = "",
    media_base64: str = "",
    media_mime: str = "",
    today_str: str | None = None,
    wallet_names: list[str] | None = None,
    default_wallet: str = "Ví cá nhân",
) -> dict[str, Any]:
    api_key = str(config.get("gemini_api_key") or "").strip()
    if not api_key:
        raise AIError("Bạn chưa nhập Gemini API Key trong mục Cài đặt.")

    model = str(config.get("gemini_model") or "gemini-4-hydrogen").strip()
    if model.startswith(("gemini-1.5", "gemini-2.0", "gemini-2.5")):
        model = "gemini-4-hydrogen"
    currency = str(config.get("currency") or "VND")
    resolved_today = today_str or _local_today_str()
    system_prompt = build_system_prompt(
        today_str=resolved_today,
        currency=currency,
        wallet_names=wallet_names,
        default_wallet=default_wallet,
    )

    parts: list[dict[str, Any]] = []
    if input_type == "text":
        parts.append({"text": f"Phân tích khoản thu/chi sau:\n{text}"})
    elif input_type == "image":
        mime, b64 = _strip_data_url(media_base64, media_mime or "image/jpeg")
        instruction = (
            "Đọc kỹ ảnh hóa đơn/biên lai/chuyển khoản này và bóc tách giao dịch thu/chi. "
            "Ghi tóm tắt nội dung đọc được vào trường transcript."
        )
        if text:
            instruction += f"\nGhi chú thêm từ người dùng: {text}"
        parts.append({"text": instruction})
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    elif input_type == "voice":
        mime, b64 = _strip_data_url(media_base64, media_mime or "audio/webm")
        # Strip codecs suffix like "audio/webm;codecs=opus" -> "audio/webm"
        clean_mime = mime.split(";")[0].strip()
        instruction = (
            "Nghe đoạn ghi âm tiếng Việt/Anh này, chép lại chính xác lời nói vào trường transcript, "
            "sau đó bóc tách tất cả giao dịch thu/chi được nhắc đến."
        )
        if text:
            instruction += f"\nGhi chú bổ sung: {text}"
        parts.append({"text": instruction})
        parts.append({"inline_data": {"mime_type": clean_mime, "data": b64}})
    else:
        raise AIError(f"Loại đầu vào không hỗ trợ: {input_type}")

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    fallback_chain = [model]
    for fb in ("gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"):
        if fb not in fallback_chain:
            fallback_chain.append(fb)

    resp = None
    used_model = model
    last_err: Exception | None = None
    for candidate_model in fallback_chain:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(candidate_model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
        )
        try:
            resp = _http_json(url, payload, headers={"Content-Type": "application/json"})
            used_model = candidate_model
            break
        except AIError as e:
            last_err = e
            msg_str = str(e)
            # Retry next model only on 404 (deprecated/not found) or 503 (temporary high demand)
            if "HTTP 404" in msg_str or "HTTP 503" in msg_str:
                continue
            raise

    if resp is None:
        raise last_err or AIError("Không thể gọi Gemini API.")

    candidates = resp.get("candidates") or []
    if not candidates:
        raise AIError("Gemini không trả về kết quả (có thể bị bộ lọc an toàn chặn hoặc lỗi dữ liệu).")

    content_parts = candidates[0].get("content", {}).get("parts", [])
    raw_text = "".join(str(p.get("text") or "") for p in content_parts)
    parsed = extract_json_object(raw_text)
    return sanitize_ai_result(
        parsed,
        source=input_type,
        provider=f"gemini:{used_model}",
        today_str=resolved_today,
        wallet_names=wallet_names,
        default_wallet=default_wallet,
    )


def _transcribe_openai_whisper(
    api_key: str,
    whisper_model: str,
    media_base64: str,
    media_mime: str,
) -> str:
    mime, b64 = _strip_data_url(media_base64, media_mime or "audio/webm")
    clean_mime = mime.split(";")[0].strip()
    ext = _extension_for_audio_mime(clean_mime)
    try:
        audio_bytes = base64.b64decode(b64)
    except Exception as e:
        raise AIError("Dữ liệu âm thanh base64 không hợp lệ.") from e

    body, content_type = _build_multipart_form(
        fields={"model": whisper_model, "language": "vi"},
        file_field="file",
        filename=f"recording.{ext}",
        content_type=clean_mime,
        file_bytes=audio_bytes,
    )
    req = urllib.request.Request(
        "https://api.openai.com/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
            return str(parsed.get("text") or "").strip()
    except urllib.error.HTTPError as e:
        err_raw = e.read().decode("utf-8", errors="replace")[:350]
        raise AIError(f"Lỗi OpenAI Whisper (HTTP {e.code}): {err_raw}") from e
    except urllib.error.URLError as e:
        raise AIError(f"Lỗi kết nối OpenAI Whisper: {e.reason}") from e


def _call_openai(
    config: dict[str, Any],
    input_type: str,
    text: str = "",
    media_base64: str = "",
    media_mime: str = "",
    today_str: str | None = None,
    wallet_names: list[str] | None = None,
    default_wallet: str = "Ví cá nhân",
) -> dict[str, Any]:
    api_key = str(config.get("openai_api_key") or "").strip()
    if not api_key:
        raise AIError("Bạn chưa nhập OpenAI API Key trong mục Cài đặt.")

    model = str(config.get("openai_model") or "gpt-4o-mini").strip()
    whisper_model = str(config.get("openai_whisper_model") or "whisper-1").strip()
    currency = str(config.get("currency") or "VND")
    resolved_today = today_str or _local_today_str()
    system_prompt = build_system_prompt(
        today_str=resolved_today,
        currency=currency,
        wallet_names=wallet_names,
        default_wallet=default_wallet,
    )

    transcript_from_whisper = ""
    user_content: Any

    if input_type == "text":
        user_content = f"Phân tích khoản thu/chi sau:\n{text}"
    elif input_type == "voice":
        transcript_from_whisper = _transcribe_openai_whisper(
            api_key=api_key,
            whisper_model=whisper_model,
            media_base64=media_base64,
            media_mime=media_mime,
        )
        if not transcript_from_whisper:
            raise AIError("Whisper không nghe rõ nội dung giọng nói. Hãy thử ghi âm lại rõ hơn.")
        prompt_text = f"Nội dung giọng nói đã chép lời:\n\"{transcript_from_whisper}\""
        if text:
            prompt_text += f"\nGhi chú bổ sung: {text}"
        user_content = prompt_text
    elif input_type == "image":
        mime, b64 = _strip_data_url(media_base64, media_mime or "image/jpeg")
        data_url = f"data:{mime};base64,{b64}"
        prompt_text = (
            "Đọc ảnh hóa đơn/biên lai chuyển khoản này và bóc tách giao dịch thu/chi. "
            "Ghi tóm tắt nội dung hóa đơn vào trường transcript."
        )
        if text:
            prompt_text += f"\nGhi chú thêm từ người dùng: {text}"
        user_content = [
            {"type": "text", "text": prompt_text},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]
    else:
        raise AIError(f"Loại đầu vào không hỗ trợ: {input_type}")

    payload = {
        "model": model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    resp = _http_json(
        "https://api.openai.com/v1/chat/completions",
        payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )

    choices = resp.get("choices") or []
    if not choices:
        raise AIError("OpenAI không trả về kết quả.")
    raw_text = str(choices[0].get("message", {}).get("content") or "")
    parsed = extract_json_object(raw_text)
    if transcript_from_whisper and not parsed.get("transcript"):
        parsed["transcript"] = transcript_from_whisper
    return sanitize_ai_result(
        parsed,
        source=input_type,
        provider=f"openai:{model}",
        today_str=resolved_today,
        wallet_names=wallet_names,
        default_wallet=default_wallet,
    )


def parse_expense_with_ai(
    config: dict[str, Any],
    input_type: str,
    text: str = "",
    media_base64: str = "",
    media_mime: str = "",
    provider_override: str | None = None,
    today_str: str | None = None,
    wallet_names: list[str] | None = None,
    default_wallet: str = "Ví cá nhân",
) -> dict[str, Any]:
    provider = (provider_override or config.get("ai_provider") or "gemini").lower().strip()
    if input_type == "text" and not text.strip():
        raise AIError("Vui lòng nhập nội dung chi tiêu.")
    if input_type in ("voice", "image") and not media_base64.strip():
        raise AIError("Thiếu dữ liệu tệp âm thanh hoặc hình ảnh.")

    if provider == "openai":
        return _call_openai(
            config,
            input_type,
            text,
            media_base64,
            media_mime,
            today_str=today_str,
            wallet_names=wallet_names,
            default_wallet=default_wallet,
        )
    return _call_gemini(
        config,
        input_type,
        text,
        media_base64,
        media_mime,
        today_str=today_str,
        wallet_names=wallet_names,
        default_wallet=default_wallet,
    )


def test_ai_connection(config: dict[str, Any], provider_override: str | None = None) -> dict[str, Any]:
    provider = (provider_override or config.get("ai_provider") or "gemini").lower().strip()
    result = parse_expense_with_ai(
        config=config,
        input_type="text",
        text="Test: Uống cafe sữa đá 35k hôm nay",
        provider_override=provider,
    )
    tx_count = len(result.get("transactions") or [])
    return {
        "ok": True,
        "provider": result.get("provider", provider),
        "message": f"Kết nối {result.get('provider', provider)} thành công! (Thử nghiệm bóc tách được {tx_count} giao dịch).",
    }
