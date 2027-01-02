# Changelog fragments for the session proxy

One file per change, written for the administrators who deploy and operate the session proxy: what they now see, type or must set. Add one with your pull request; CI fails a pull request that changes this package without one. The files are compiled into `src/acex_session_proxy/changelog.json` when a release is cut, which stamps the version and date, so never edit that file. The notes appear under Settings > What's new.

```
python scripts/changelog.py new session-proxy --kind added --title "..."
```

Same format and rules as the backend's: see `backend/changelog.d/README.md` and `docs/guides/changelog.md`.
