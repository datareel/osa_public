# Changelog

## 2026.208-alpha1

- One OSA: the C++ code base (osa_prod) and its Python twin (osa_public), under names with no version number.
- Fixed, in both code bases: a virtual short still held when the day ended was covered at 20:00 at its last price, which
  could be hours old (a stock that stopped trading at 13:00). It is now carried to the next session and covered at its
  first real price, its first bar or the ask of its first usable quote, as a leftover long already was. Shorts at a
  real broker are handled as before.
- Fixed in the Python code: replaying a day read none of an AI core's recorded answers that came a minute or more after
  their questions, so the replay traded without them.
- Comments and settings files name internal change numbers (A1 and later). That change list is not part of this source tree.
