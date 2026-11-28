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
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.budgets (
  id TEXT PRIMARY KEY,
  month TEXT NOT NULL,
  category TEXT NOT NULL,
  amount DOUBLE PRECISION NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (month, category)
);

CREATE INDEX IF NOT EXISTS idx_finai_tx_date ON public.transactions (date DESC);
CREATE INDEX IF NOT EXISTS idx_finai_budget_month ON public.budgets (month);

-- Cho phép dùng cá nhân với anon key (nếu dùng công khai nhiều người dùng, hãy cấu hình Auth + RLS chặt hơn)
ALTER TABLE public.transactions DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.budgets DISABLE ROW LEVEL SECURITY;
