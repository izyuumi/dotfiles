# 01 Import one page and read it back

Thinnest full path: file → store → `memdb get`.

- Schema with delete, text-change and cycle guards; 0700/0600 permissions.
- `migrate` imports one Knowledge page; `get` returns its exact bytes.
- `migrate --dry-run` prints counts and leaves no file behind.

Blocked by: nothing.
