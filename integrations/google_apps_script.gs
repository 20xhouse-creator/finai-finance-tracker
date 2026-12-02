/**
 * FinAI — Google Sheets Sync Web App (Google Apps Script)
 *
 * HƯỚNG DẪN CÀI ĐẶT NHANH (2 phút):
 * 1. Tạo một Google Sheet mới tại https://sheets.new
 * 2. Vào menu Tiện ích mở rộng (Extensions) -> Apps Script.
 * 3. Xóa code mẫu và dán toàn bộ đoạn code này vào -> Lưu (Ctrl+S).
 * 4. (Tùy chọn) Đặt SECRET_TOKEN bên dưới để bảo vệ Web App của bạn.
 * 5. Nhấn Triển khai (Deploy) -> Tùy chọn triển khai mới (New deployment):
 *    - Loại: Ứng dụng web (Web app)
 *    - Thực thi dưới tên: Tôi (Me)
 *    - Ai có quyền truy cập: Bất kỳ ai (Anyone)
 * 6. Copy đường link Web App URL và dán vào mục Cài đặt -> Google Sheets trong FinAI.
 */

const SECRET_TOKEN = ""; // Nếu đặt chuỗi bí mật tại đây, hãy nhập trùng khớp vào FinAI Settings.

const TX_SHEET = "Transactions";
const BUDGET_SHEET = "Budgets";
const WALLET_SHEET = "Wallets";

const TX_HEADERS = [
  "id",
  "date",
  "type",
  "amount",
  "category",
  "description",
  "merchant",
  "source",
  "ai_provider",
  "note",
  "created_at",
  "wallet",
];

const BUDGET_HEADERS = ["id", "month", "category", "amount", "updated_at", "wallet"];
const WALLET_HEADERS = ["id", "name", "icon", "color", "initial_balance", "note", "created_at"];

const DEFAULT_WALLETS = [
  ["vi-ca-nhan", "Ví cá nhân", "👤", "#4f46e5", 0, "Chi tiêu cá nhân hằng ngày", new Date().toISOString()],
  ["vi-gia-dinh", "Ví gia đình", "🏠", "#10b981", 0, "Quỹ sinh hoạt gia đình", new Date().toISOString()],
];

function getOrCreateSheet(name, headers) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
    sheet.appendRow(headers);
    sheet.getRange(1, 1, 1, headers.length).setFontWeight("bold");
    sheet.setFrozenRows(1);
  } else if (sheet.getLastRow() === 0) {
    sheet.appendRow(headers);
  }
  return sheet;
}

function formatCellVal(val, header) {
  if (val instanceof Date) {
    const tz = Session.getScriptTimeZone();
    if (header === "date") return Utilities.formatDate(val, tz, "yyyy-MM-dd");
    if (header === "month") return Utilities.formatDate(val, tz, "yyyy-MM");
    return Utilities.formatDate(val, tz, "yyyy-MM-dd'T'HH:mm:ss");
  }
  return val;
}

function sheetToObjects(sheet, headers) {
  const lastRow = sheet.getLastRow();
  if (lastRow <= 1) return [];
  const values = sheet.getRange(2, 1, lastRow - 1, headers.length).getValues();
  return values
    .filter((row) => row[0] !== "")
    .map((row) => {
      const obj = {};
      headers.forEach((h, i) => {
        obj[h] = formatCellVal(row[i], h);
      });
      return obj;
    });
}

function safeTextRow(obj, headers) {
  return headers.map((h) => {
    const v = obj[h] ?? "";
    // Prefix date & month with apostrophe so Google Sheets keeps plain text (no Date timezone shift!)
    if ((h === "date" || h === "month") && v !== "") {
      return "'" + String(v);
    }
    return v;
  });
}

function jsonOut(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(
    ContentService.MimeType.JSON
  );
}

function doPost(e) {
  try {
    const req = JSON.parse(e.postData.contents || "{}");
    if (SECRET_TOKEN && req.token !== SECRET_TOKEN) {
      return jsonOut({ ok: false, error: "Sai Secret Token!" });
    }

    const action = req.action;
    const payload = req.payload || {};

    if (action === "ping") {
      getOrCreateSheet(TX_SHEET, TX_HEADERS);
      getOrCreateSheet(BUDGET_SHEET, BUDGET_HEADERS);
      const ws = getOrCreateSheet(WALLET_SHEET, WALLET_HEADERS);
      if (ws.getLastRow() <= 1) {
        DEFAULT_WALLETS.forEach((w) => ws.appendRow(w));
      }
      return jsonOut({
        ok: true,
        message: "Kết nối Google Sheets thành công! Tab Transactions, Budgets & Wallets đã sẵn sàng.",
      });
    }

    if (action === "list_wallets") {
      const sheet = getOrCreateSheet(WALLET_SHEET, WALLET_HEADERS);
      if (sheet.getLastRow() <= 1) {
        DEFAULT_WALLETS.forEach((w) => sheet.appendRow(w));
      }
      const rows = sheetToObjects(sheet, WALLET_HEADERS);
      return jsonOut({ ok: true, wallets: rows });
    }

    if (action === "upsert_wallet") {
      const sheet = getOrCreateSheet(WALLET_SHEET, WALLET_HEADERS);
      const w = payload.wallet;
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
        for (let i = 0; i < ids.length; i++) {
          if (String(ids[i][0]) === String(w.id)) {
            sheet.getRange(i + 2, 1, 1, WALLET_HEADERS.length).setValues([WALLET_HEADERS.map((h) => w[h] ?? "")]);
            return jsonOut({ ok: true });
          }
        }
      }
      sheet.appendRow(WALLET_HEADERS.map((h) => w[h] ?? ""));
      return jsonOut({ ok: true });
    }

    if (action === "delete_wallet") {
      const sheet = getOrCreateSheet(WALLET_SHEET, WALLET_HEADERS);
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
        for (let i = ids.length - 1; i >= 0; i--) {
          if (String(ids[i][0]) === String(payload.id)) {
            sheet.deleteRow(i + 2);
            return jsonOut({ ok: true, deleted: true });
          }
        }
      }
      return jsonOut({ ok: true, deleted: false });
    }

    if (action === "list_transactions") {
      const sheet = getOrCreateSheet(TX_SHEET, TX_HEADERS);
      let rows = sheetToObjects(sheet, TX_HEADERS);
      if (payload.month) {
        rows = rows.filter((r) => String(r.date || "").startsWith(payload.month));
      }
      return jsonOut({ ok: true, transactions: rows });
    }

    if (action === "add_transactions") {
      const sheet = getOrCreateSheet(TX_SHEET, TX_HEADERS);
      const existing = sheetToObjects(sheet, TX_HEADERS);
      const existingIds = new Set(existing.map((r) => String(r.id)));
      const list = payload.transactions || [];
      list.forEach((tx) => {
        if (!existingIds.has(String(tx.id))) {
          sheet.appendRow(safeTextRow(tx, TX_HEADERS));
        }
      });
      return jsonOut({ ok: true, count: list.length });
    }

    if (action === "update_transaction") {
      const sheet = getOrCreateSheet(TX_SHEET, TX_HEADERS);
      const tx = payload.transaction;
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
        for (let i = 0; i < ids.length; i++) {
          if (String(ids[i][0]) === String(tx.id)) {
            sheet
              .getRange(i + 2, 1, 1, TX_HEADERS.length)
              .setValues([safeTextRow(tx, TX_HEADERS)]);
            return jsonOut({ ok: true });
          }
        }
      }
      return jsonOut({ ok: false, error: "Không tìm thấy giao dịch để cập nhật." });
    }

    if (action === "delete_transaction") {
      const sheet = getOrCreateSheet(TX_SHEET, TX_HEADERS);
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
        for (let i = ids.length - 1; i >= 0; i--) {
          if (String(ids[i][0]) === String(payload.id)) {
            sheet.deleteRow(i + 2);
            return jsonOut({ ok: true, deleted: true });
          }
        }
      }
      return jsonOut({ ok: true, deleted: false });
    }

    if (action === "list_budgets") {
      const sheet = getOrCreateSheet(BUDGET_SHEET, BUDGET_HEADERS);
      let rows = sheetToObjects(sheet, BUDGET_HEADERS);
      if (payload.month) {
        rows = rows.filter((r) => String(r.month) === String(payload.month));
      }
      return jsonOut({ ok: true, budgets: rows });
    }

    if (action === "upsert_budget") {
      const sheet = getOrCreateSheet(BUDGET_SHEET, BUDGET_HEADERS);
      const b = payload.budget;
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const rows = sheet.getRange(2, 1, lastRow - 1, BUDGET_HEADERS.length).getValues();
        for (let i = 0; i < rows.length; i++) {
          const rowMonth = String(formatCellVal(rows[i][1], "month"));
          if (rowMonth === String(b.month) && String(rows[i][2]) === String(b.category)) {
            sheet
              .getRange(i + 2, 1, 1, BUDGET_HEADERS.length)
              .setValues([safeTextRow(b, BUDGET_HEADERS)]);
            return jsonOut({ ok: true });
          }
        }
      }
      sheet.appendRow(safeTextRow(b, BUDGET_HEADERS));
      return jsonOut({ ok: true });
    }

    if (action === "delete_budget") {
      const sheet = getOrCreateSheet(BUDGET_SHEET, BUDGET_HEADERS);
      const lastRow = sheet.getLastRow();
      if (lastRow > 1) {
        const rows = sheet.getRange(2, 1, lastRow - 1, BUDGET_HEADERS.length).getValues();
        for (let i = rows.length - 1; i >= 0; i--) {
          const rowMonth = String(formatCellVal(rows[i][1], "month"));
          if (rowMonth === String(payload.month) && String(rows[i][2]) === String(payload.category)) {
            sheet.deleteRow(i + 2);
            return jsonOut({ ok: true, deleted: true });
          }
        }
      }
      return jsonOut({ ok: true, deleted: false });
    }

    return jsonOut({ ok: false, error: "Action không hợp lệ: " + action });
  } catch (err) {
    return jsonOut({ ok: false, error: String(err) });
  }
}
