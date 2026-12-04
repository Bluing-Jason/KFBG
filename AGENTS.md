# KFBG change and release rules

- Keep `v1.0.1` as the original archived baseline. Continue future work from the latest verified KFBG release.
- Record each software update in `VERSION`, `package.json`, `CHANGELOG.md` and the source manifest. Keep a matching commit, annotated tag and GitHub release.
- Use version branches such as `versioning-v1.0.2`; do not add a `codex/` prefix.
- Production deployment requires the user's explicit agreement. A direct request to update production provides authorization for that stated update; do not deploy unrelated changes.
- Back up the current production code and database, and validate a private clone before cutover. Preserve existing accounts, credentials, calibration and historical data except where the user explicitly requests a particular change.
- Permission to omit importing test history does not authorize deleting production history. Never overwrite the live database with a test copy.
- Keep equipment registration and platform monitoring thresholds separate from physical device configuration. Do not modify field Base, Console, USB or hardware parameters without explicit authorization.
- Preserve unrelated IoT services and their independent tunnel/collector. Never start the retired IoT test services while working on KFBG.
- The user's 2026-12-04 cutover request retires the test KFBG as well. Keep its four services masked, its HTTP/API listeners closed and the Base-to-test KFBG tunnel disabled unless a new explicit request reverses retirement. Production KFBG uses its own direct Base tunnel on loopback 47392; do not restore the intermediate test-host proxy or borrow the IoT listener.
- Keep real tokens, passwords, private keys, databases, operational snapshots and backups out of Git. Use examples with fictional identities.
- For NVRs and cameras, settings are read-only. Provide suggested values and steps for the user rather than applying configuration writes.
