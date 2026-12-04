create table if not exists documents (
  id bigserial primary key,
  full_name text,
  national_id text,
  phone text,
  case_no text,
  code text,
  kind text not null default 'document',
  file_name text,
  tg_file_id text,
  bale_file_id text,
  uploaded_by text,
  created_at timestamptz not null default now()
);
create index if not exists idx_doc_nid on documents(national_id);
create index if not exists idx_doc_phone on documents(phone);
create index if not exists idx_doc_case on documents(case_no);
create index if not exists idx_doc_code on documents(code);
create index if not exists idx_doc_name on documents(full_name);

create table if not exists sessions (
  key text primary key,
  data jsonb not null default '{}'::jsonb
);

alter table documents enable row level security;
alter table sessions enable row level security;
