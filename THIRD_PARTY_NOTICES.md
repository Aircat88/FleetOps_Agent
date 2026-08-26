# Third-Party Notices

## Claude Code source snapshot

Phase 9 context compaction, SessionWorkingSummary, Memory policy, review and
selector prompts are adapted from the `claude-code-main` source-only snapshot
dated 2026-08-24. Their locked source hashes, runtime hashes and FleetOps
adaptation manifests are maintained in `tests/fixtures/prompts/claude_prompt_golden.json`.
The runtime registry is `fleetops/prompts/catalog.py`; it preserves attribution
and does not copy Claude Code's file writes, team scope, or permission model.

## Claude Code Phase 10 tool contracts

Phase 10.2 File, Web Search, local PowerShell, and LSP tool contracts use the
approved `claude-code-main` source snapshot dated 2026-08-24 as a comparison
and adaptation source. `tests/fixtures/prompts/phase10_tool_provenance.json`
locks every adopted source file and symbol, source hash, FleetOps runtime file
hash, adaptation statement, and the applicable internal license authority.
`run_verification` is a FleetOps-original declared-command contract and is
explicitly recorded as such in the same manifest. FleetOps does not copy
Claude Code's direct filesystem permissions, shell permissions, or product
services.

## nanobot 0.2.2 document preparation

`fleetops/infrastructure/attachments/nanobot_document_extractor.py` preserves
the bounded PDF/Office/text extraction behaviour of
`nanobot/utils/document.py` from nanobot-ai 0.2.2.  The wrapper is byte based
and adds FleetOps managed-attachment lifecycle and source labels.

MIT License — Copyright (c) nanobot-ai contributors.

## nanobot Phase 10 visual baseline

Phase 10 server-management surfaces reuse the frozen nanobot WebUI primitives
and interaction patterns. `webui/nanobot-phase10-ui-manifest.json` records the
upstream paths, SHA-256 locks, FleetOps adaptation points, and the required
visual or interaction regression tests. It does not import nanobot business
APIs or backend services.

## Pillow (optional)

`image_derivative.py` uses Pillow only when a provider explicitly requests an
image derivative.  Pillow is distributed under the HPND/PIL license; it is an
optional runtime dependency and is not bundled by FleetOps.

## OpenCode

FleetOps Phase 5.5.1 behavior for streamed LLM event processing, prompt queueing,
and interrupt handling was adapted from OpenCode commit
`bc2d3df05f882dcc3291208e69881e625fd55c31`, including these source areas:

- `packages/opencode/src/session/llm/ai-sdk.ts`
- `packages/opencode/src/session/processor.ts`
- `packages/opencode/src/cli/cmd/run/runtime.queue.ts`
- `packages/opencode/src/cli/cmd/run/footer.ts`

MIT License

Copyright (c) 2025 opencode

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
