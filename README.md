# igip — Instagram Copyright Auto-Submit (Supabase)

Har report ke liye naya temp mailbox, usi email se Meta IP form submit,
verification auto-confirm, admin panel me poora inbox archive.

## Setup
1. Supabase project, SQL editor me db/schema.sql
2. Private bucket `igip`
3. cp .env.example .env bharo
4. docker compose up -d --build
5. docker compose exec api python -m app.bootstrap
