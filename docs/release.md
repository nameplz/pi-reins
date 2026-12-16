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
- [ ] Before declaring an improvement, find a candidate with a measurable advantage in development, then run authorized holdout trials once the [Dev-only admission policy](evaluation.md#current-v3-grading-and-admission) supports them. Publish only sanitized aggregates. A release of the current experimental package must not claim an improvement.
- [x] Push the reviewed source and tag `v0.1.0` in the approved public repository. The remote uses Git SHA-256; the staged tree was checked byte-for-byte against the initial local SHA-1 tree before the matching SHA-256 commit was published.
- [x] From a clean Pi 1.9.1 profile, install from the actual public remote, update `841aee6` → `07f6bfc`, filter out and restore the prompt, roll back to `v0.1.0`, confirm a pinned update does not advance it, and remove it.
- [x] Publish the GitHub [experimental prerelease](https://github.com/nameplz/pi-reins/releases/tag/v0.1.0) and attach only the verified five-file archive. npm publication was not requested and remains disabled.

## Evaluation closeout (unreleased)

[Round 5 and the final adoption decision](resume-after-edit-results.md): no new adaptive resource, no live holdout, and no new external release. The existing `v0.1.0` tag and published archive remain unchanged; the checksum above applies to that historical artifact, not the current checkout with revised documentation.

The closeout preflight ran `npm test` (36), `npm run test:pi`, `npm run test:runtime`, `npm run test:catalog` (42 public entries; no real credentials), `npm pack --dry-run --json`, and `git diff --check`. The checkout's archive still has exactly `LICENSE`, `NOTICE.md`, `README.md`, `package.json`, and `prompts/reins-verify.md`. npm publication remains disabled. Both public external benchmark manifests passed their field allowlist; no hidden tests or gold-file lists are in those manifests.

Before a future external release, obtain owner approval, recheck the exact Git tree and archive, and recheck license and provider/account terms. Keep private fixtures and graders, experiment logs, transcripts, credentials, and the original brief out of both distribution paths. No special credential renewal was attempted.
