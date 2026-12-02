-- FinAI — Supabase PostgreSQL Schema
-- HƯỚNG DẪN:
-- 1. Mở dự án trên https://supabase.com -> SQL Editor -> New query
-- 2. Dán toàn bộ đoạn SQL này và nhấn Run
-- 3. Vào Project Settings -> API để copy Project URL và anon public key vào FinAI Settings

CREATE TABLE IF NOT EXISTS public.transactions (
  id TEXT PRIMARY KEY,
  date TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('expense', 'income')),
  amount DOUBLE PRECISION NOT NULL,
  category TEXT NOT NULL,
  description TEXT NOT NULL,
  merchant TEXT DEFAULT '',
  source TEXT DEFAULT 'manual',
  ai_provider TEXT DEFAULT '',
  note TEXT DEFAULT '',
  wallet TEXT DEFAULT 'Ví cá nhân',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.budgets (
  id TEXT PRIMARY KEY,
  month TEXT NOT NULL,
  wallet TEXT DEFAULT '',
  category TEXT NOT NULL,
  amount DOUBLE PRECISION NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (month, wallet, category)
);

CREATE TABLE IF NOT EXISTS public.wallets (
  id TEXT PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  icon TEXT DEFAULT '👛',
  color TEXT DEFAULT '#4f46e5',
  initial_balance DOUBLE PRECISION DEFAULT 0,
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

-- Bổ sung cột wallet & nâng cấp khóa UNIQUE nếu bạn đã tạo bảng trước đây (không mất dữ liệu cũ):
ALTER TABLE public.transactions ADD COLUMN IF NOT EXISTS wallet TEXT DEFAULT 'Ví cá nhân';
UPDATE public.transactions SET wallet = 'Ví cá nhân' WHERE wallet IS NULL OR wallet = '';

ALTER TABLE public.budgets ADD COLUMN IF NOT EXISTS wallet TEXT DEFAULT '';
UPDATE public.budgets SET wallet = '' WHERE wallet IS NULL;
ALTER TABLE public.budgets DROP CONSTRAINT IF EXISTS budgets_month_category_key;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'budgets_month_wallet_category_key'
  ) THEN
    ALTER TABLE public.budgets ADD CONSTRAINT budgets_month_wallet_category_key UNIQUE (month, wallet, category);
  END IF;
END $$;

INSERT INTO public.wallets (id, name, icon, color, initial_balance, note, created_at)
VALUES
  ('vi-ca-nhan', 'Ví cá nhân', '👤', '#4f46e5', 0, 'Chi tiêu cá nhân hằng ngày', NOW()::text),
  ('vi-gia-dinh', 'Ví gia đình', '🏠', '#10b981', 0, 'Quỹ sinh hoạt chung gia đình', NOW()::text)
ON CONFLICT (id) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_finai_tx_date ON public.transactions (date DESC);
CREATE INDEX IF NOT EXISTS idx_finai_budget_month ON public.budgets (month);

-- Cho phép dùng cá nhân với anon key (nếu dùng công khai nhiều người dùng, hãy cấu hình Auth + RLS chặt hơn)
ALTER TABLE public.transactions DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.budgets DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.wallets DISABLE ROW LEVEL SECURITY;
