# Release checklist

Experimental Pi Package `0.1.0`. The scope of this first release is a measured, opt-in prompt and its reproducible evaluation tooling, not an improvement claim.

- [x] Check `pi-package` keyword and explicit resource metadata against Pi 1.9.1.
- [x] Real Pi install, discovery, disable and removal in a disposable profile.
- [x] Real Pi Git install, unpinned update, pinned reconciliation, rollback across two local test tags and removal via local URL rewrite. This smoke test is distinct from the public-remote verification below.
- [x] Confirm no bundled provider, external libraries, vendored source, or install scripts; MIT license and third-party reference notice included.
- [x] Build `.reins/pi-reins-0.1.0.tgz`, verify its exact five-file payload, and install/discover/remove the extracted archive in an empty Pi profile. SHA-256: `3f45061333542ab13cf7b99cb3e23950878d56e324441a4bf0d85e4f70dabd87`. No auth, eval logs, test fixtures or original brief in the npm artifact; publication stays disabled with `private: true`.
- [x] No modification of Pi core or the normal profile.
- [x] Owner approved experimental `0.1.0` publication excluding the original research brief, experiment logs, and credentials. The staged Git tree is checked separately from the npm allowlist.
- [x] Real clean-profile OpenAI OAuth login, exact model selection from Pi's offline catalog, inference + tool calls, and logout.
- [x] Run the authorized single-file and maintenance dev stock/candidate comparisons; local [aggregate report](pilot-results.md), no publication. No holdout requests after the dev gate failed.
- [x] Verify public catalog refresh in a clean profile without real credentials (`npm run test:catalog`); 42 OpenAI entries persisted in the test. The authenticated benchmark intentionally uses Pi's built-in catalog.
- [x] With a loopback provider, abort an active Bash command through public Pi RPC and reopen the same session in a new process. The checkpoint survived and the cancelled command tail did not run; this is not a long-running GPT benchmark.
- [ ] Verify naturally occurring credential renewal with an authorized account. Recheck provider and upstream terms at release.
- [ ] Before declaring an improvement, find a candidate with a measurable advantage in development, then run authorized holdout trials. Publish only sanitized aggregates. A release of the current experimental package must not claim an improvement.
- [x] Push the reviewed source and tag `v0.1.0` in the approved public repository. The remote uses Git SHA-256; the staged tree was checked byte-for-byte against the initial local SHA-1 tree before the matching SHA-256 commit was published.
- [x] From a clean Pi 1.9.1 profile, install from the actual public remote, update `841aee6` → `07f6bfc`, filter out and restore the prompt, roll back to `v0.1.0`, confirm a pinned update does not advance it, and remove it.
- [x] Publish the GitHub [experimental prerelease](https://github.com/nameplz/pi-reins/releases/tag/v0.1.0) and attach only the verified five-file archive. npm publication was not requested and remains disabled.

## Follow-up preflight (unreleased)

The [diff-reviewer follow-up](diff-reviewer-experiment.md) is an evaluation-only change. `npm pack --dry-run --json` still lists only `LICENSE`, `NOTICE.md`, `README.md`, `package.json`, and `prompts/reins-verify.md`. The published tag and archive are unchanged. `npm test` (33), `npm run test:pi`, `npm run test:runtime`, and `npm run test:catalog` (42 public entries, no real credentials) passed. Both public external benchmark manifests passed the field allowlist and were unchanged in this follow-up. Before any new external release, recheck the exact Git tree as well as the package archive, recheck license/account terms, and obtain owner approval for that release. Do not publish private fixtures, graders, credentials, raw transcripts, or the original brief.
