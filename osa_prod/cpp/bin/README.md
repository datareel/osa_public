# bin

The built osa_prod programs. CMake writes them here on each node; they are never committed (`.gitignore`).

| | |
|---|---|
| Status | build output |
| Builds | every target of `cpp/CMakeLists.txt` |

## Notes

A running program is replaced by building the new one under another name and renaming it over the old one, never by
copying over it.
