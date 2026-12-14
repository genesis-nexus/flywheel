# Self-build lessons

- Check every PR or issue number against GitHub before citing it (#97).
- List only changes in the release merge range in the release notes; do not credit older behavior as new (#97).
- Change only what the issue names; leave nearby text and commands alone (#95, #96).
- Make acceptance checks observable in the code or output, not contrived (#95).
- Use `.get` and skip entries when a caller may pass a partial profile instead of indexing directly, and keep existing tests passing (#110).
- Name items by the key the code uses, not by a guess (#111).
- Keep the patch under 24,000 bytes; split the brief if the patch will not fit (#100).
