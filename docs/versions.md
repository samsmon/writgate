# Versions and pins

Every released version with its commit SHA, moved out of the README. Always pin to a commit SHA. The rules block is the same across v2.x unless [`CHANGELOG.md`](../CHANGELOG.md) says otherwise.

| Version | Commit SHA | Notes |
|---|---|---|
| v2.8.0 | `60d09c099307f0f6226ff3424aa4771761e389df` | Current. Empirical benchmark evaluation (26x token inflation reduction), policy guard hardening, commit-mine git isolation, sync-agent-workflows, review-queue and ask-agent diagnostic tools, localized review headings |
| v2.7.0 | `c1c8a8c1471069fb0e188eeaff69b8e8db6564a8` | Previous. Security audit skill (mandatory gate, section 14) vendored from cloudflare/security-audit-skill |
| v2.6.0 | `7226d03db147db12f6047cf3f4d0fb31ca76b251` | Previous. Workspace quarantine, telemetry ledger, stdio MCP server, live terminal watch dashboard, disjoint-scope DAG batching, capability runtime routing, governance hardening, fnmatch glob matching, and install modularization |
| v2.5.1 | `672eeab0556f87494a86bdfcbfb49eeb7d163fcf` | Previous. Added `figcraft-design` skill to kit suite, manifest distribution for Claude Code & Antigravity |
| v2.5.0 | `ad7690a20ecb09eec27d0d7bd2d3f46ce11324e8` | Previous. Multi-agent host orchestrator, JSON schema contracts, active lock guard, governance pipeline, anti-monolith rules & skills suite |
| v2.4.0 | `b6404a60c1d5f95c7ac152f88a08dc8315f4b2f3` | Previous. Chief and worker rule, `worker-check`, English-only rule, non-interactive clause, LF line endings |
| v2.3.2 | `32c29b658bf45e00ccf2a3c2915a2bdb48cc4499` | Use this or later with Antigravity |
| v2.3.1 | `8fcf69b0e9e97c698a489d133f523c6d99c83a0f` | Ships an Antigravity hook the IDE cannot run |
| v2.3.0 | `bca34a37edd8725fa2875c0f831d583c5500f7c1` | Cannot finish a hidden-mode install on Windows; same Antigravity hook problem |
| v2.2.0 | `bb594df1a2e18a143cc55e911872a0cb33cc8312` | Git policy rework, hidden mode |
| v2.1.0 | `aebfb4a20bacaa3ae0b446b7bd3ae28e05c658cf` | Guard adapters beyond Claude Code |
| v2.0.0 | `5baef69cde25b196ad2c0cb19fc9595fa50e80ab` | First v2 |
| v1 | `e6061fec3e4388efd73d2b0e62525972e3f1acc1` | v1 rules, no kit; stays valid for projects that remain on v1 |

From v2.4.0 on, every release also has a git tag and a GitHub release; pin the tag's commit SHA the same way. The tags `exp-pilot-f0` (`2f9900d`) and `exp-main-f1` (`1d23474`) are research freezes of the orchestrator, not releases.
