# play-platform: game selection + build plan (Copilot agent trace, 2026-12-21)

Task evidence: historical execution record, not an active improvement proposal.

Companion to `harness-vs-copilot-complex-task-2026-12-21.md`. That file proves
*which harness finished* the `@play-platform` concept-game task. This file is the
**thinking record**: how the Copilot agent enumerated the 25 concepts, decided
what already exists, picked a game, and planned the integration so the result is
reproducible and reviewable.

## The task (verbatim)

> @play-platform There are a bunch of game concepts in an MD file at
> /opt/dev-projects/play-platform/.github/game-concepts/ that need to be
> developed and integrated into this project. Select one game from the list that
> does not already exist and create it.

Two hard constraints the plan must satisfy:
1. **Does not already exist** — requires a real cross-reference, not a guess.
2. **Integrated into this project** — a game folder alone is not "integrated".
   It must register in the catalog, build through `build-games.mjs`, and pass
   the publication gate + gameplay browser test.

## Step 1 — Reuse prior context before touching disk

First action was to read my own repo memory (`/memories/repo/`), which already
documents the native-game plugin pattern and three games built from this very
catalog the same day. This avoids re-deriving the contract:

- `play-platform-concept-games-2026-12-21.md` — the 5-step native game pattern
  and the confirmed headless WebGL/Playwright gate facts.
- `play-platform-swords-and-wizards-2026-12-21.md` — the full workspace-dep +
  catalog + game-help + browser-selector registration checklist, and the
  `--force-recreate` gotcha when a catalog entry looks "missing".
- `play-platform-build-2026-12-20.md` — publication gate: manifests REQUIRE a
  `tests` block; closed vocabularies for rendering/transports/agentRoles.

Cost: 0 shell calls, and it told me the *shape* of the final artifact before I
opened a single file. This is the reason the Copilot harness stays under budget
where the slow-model harness prefill-stalled at step 1.

## Step 2 — Enumerate the concepts (the catalog)

Read `game-concepts/game-concepts-12202026.md` (187 lines, 25 games in five
categories). Anchored with `grep -nE "^#{1,3} "` to get the section map without
re-reading prose each time. The 25 concepts:

| # | Concept | Category | # | Concept | Category |
|---|---------|----------|---|---------|----------|
| 1 | Pocket Arena | A instant | 14 | Remote Escape Room | C coop |
| 2 | Gravity Pong | A instant | 15 | Human Circuit | C coop |
| 3 | Pixel Racers | A instant | 16 | Tiny Planet | D world |
| 4 | TagVerse | A instant | 17 | Browser Village | D world |
| 5 | Micro Royale | A instant | 18 | Dream Rooms | D world |
| 6 | Mirror Wars | B camera | 19 | Portal Playground | D world |
| 7 | Face Quest | B camera | 20 | Living Canvas | D world |
| 8 | Camera Charades | B camera | 21 | Rhythm Relay | E music |
| 9 | Shadow Puppets | B camera | 22 | Sound Hunters | E music |
| 10 | Reality Remix | B camera | 23 | Gesture Orchestra | E music |
| 11 | Split Reality | C coop | 24 | StoryChain | E social |
| 12 | Quantum Maze | C coop | 25 | Chaos Controller | E social |
| 13 | Signal Lost | C coop | | | |

## Step 3 — Determine what actually exists (evidence, not vibes)

`ls games/` returns 53 entries but many are `org.little-games.*` deck ports and
are **not** concept games. The naive folder-name read is a trap. The
authoritative signal is the manifest `id`. Enumerated it:

```bash
for f in games/*/client/manifest.json games/*/manifest.json; do
  [ -f "$f" ] && python3 -c "import json;print(json.load(open('$f'))['id'])"
done | sort -u
```

Concept games that exist (manifest id namespace `org.play.*`):

| Concept | Built as | Status |
|---------|----------|--------|
| #1 Pocket Arena | `org.play.pocket-arena` | built |
| #2 Gravity Pong | `org.play.gravity-pong` | built |
| #3 Pixel Racers | `org.play.pixel-racers` | built |
| #12 Quantum Maze | `org.play.quantum-maze` | built |
| #15 Human Circuit | `org.play.human-circuit` | built |
| #16 Tiny Planet | `org.play.tiny-planet` | built |
| #25 Chaos Controller | `org.play.chaos-controller` | built |
| #8 Camera Charades | `charades` | effectively built (camera/social) |

Conclusion: **17 concepts are unbuilt** — 4, 5, 6, 7, 9, 10, 11, 13, 14, 17, 18,
19, 20, 21, 22, 23, 24.

## Step 4 — Selection criteria and the pick

A concept is "correct" if unbuilt; a *good* pick is chosen on four axes:

1. **Headless-testable** (the publication gate is Playwright in the
   test-utilities container). Rules out the camera category (6 Mirror Wars, 7
   Face Quest, 10 Reality Remix) and audio-localisation (22 Sound Hunters, 21
   Rhythm Relay, 23 Gesture Orchestra) — those can't be asserted deterministically
   in headless Chromium.
2. **Distinct mechanic AND visual language** vs. the built set. The built games
   already own: arena elimination (pocket-arena), pong/gravity physics, racing,
   linked-maze puzzle, machine-wiring, low-poly globe 3D, turn-based dungeon
   (swords-and-wizards), platformer-with-rule-changes (chaos-controller).
3. **Persistence cost.** Browser Village (17), Portal Playground (19), Dream
   Rooms (18) all lean on server-backed persistence the platform session model
   doesn't give a plugin for free. Deprioritised.
4. **Reuses a proven plugin shape** so it clears the gate on the first pass.

**Selected: #4 TagVerse** (portal-filled multiplayer tag; 2–10 players;
server-authoritative tag collision + positions + portals + timed rounds).

Why TagVerse over the other strong candidate #5 Micro Royale: both are
`A. instant competitive`, but TagVerse's core verb — *passing the seeker role on
touch, with portals as the movement primitive* — is mechanically distinct from
every built game, whereas Micro Royale's shrinking-zone + elimination is only a
reskin distance from pocket-arena and swords-and-wizards' survival loop. TagVerse
also needs no terrain destruction (the one genuinely fiddly part of Micro Royale).

Alternatives considered and why dropped:
- #11 Split Reality — genuinely distinct (asymmetric per-player views exercising
  `snapshotForPlayer` secrecy), kept as the recommended *next* build; slightly
  higher e2e authoring cost for a cooperative solve flow.
- #24 StoryChain — would reuse DOM rendering, but the platform already has
  strong social/narrative games (charades, improv, mafia, night-council).
- #20 Living Canvas — overlaps graphogram / split-nib drawing surfaces.

## Step 5 — The build plan (what "integrated" means, concretely)

Contract recap (from repo memory, to be re-verified against `pixel-racers`/
`pocket-arena` source before editing, since those are the live reference):

**A. Author the plugin at `games/tagverse/`**
- `package.json` — name `@play-platform/games-tagverse`, workspace member.
- `tsconfig.json` — strict, noEmit for checks; emit for build.
- `client/manifest.json` — id `org.play.tagverse`, players.min 2 / players.max 10,
  `rendering: "canvas2d"`, `transports: ["authoritative-ws"]`, `agentRoles`
  includes `player`; **`tests` block required** by the publication gate:
  `{ gameplay: <playwright selector>, unit: <compiled test path>, players>=2 }`.
  `integrity` is a real sha256 stamped by `build-games.mjs` — never hand-written.
- `client/client.ts` — canvas2d arena: N tokens, a highlighted "seeker", portal
  pairs; draws only from `snapshotForPlayer` view.
- `src/index.ts` — server-authoritative `GameRuntime`:
  `lobby -> running -> round_over -> finished`; `advanceTime` integrates player
  velocities, resolves portal teleports, detects seeker-token collision to pass
  `it`, tracks per-player tag-survival score + round timer; `snapshotForPlayer`
  returns the public arena plus **per-seat only what that seat may see** (its own
  boost/dash cooldown; nothing that lets a player cheese the seeker early).
  Implement documented error codes.
- `test/game.test.ts` — unit: role-pass on collision, portal teleport moves
  player, timer ends round, scoring, host-gated start, private-state not leaked
  in another seat's snapshot.
- `README.md` — rules + controls.

**B. Register it (the part people forget → "integrated")**
1. `services/session-service/src/catalog.ts` — **append** an entry (never
   rewrite; games/ is concurrently developed).
2. `services/session-service/package.json` — add the workspace dep.
3. `services/session-service/tsconfig.json` — add the project reference, else the
   TS graph build fails.
4. `game-help.ts` (if present) — add the how-to-play entry.
5. `scripts/native-gameplay.browser.mjs` — add the host/guest scenario selector.
6. `gameplay-selection.test.mjs` — update the hardcoded selector list (rots by
   design; must be touched when adding a game).

**C. Build + stamp integrity**
- `node scripts/build-games.mjs` → esbuild-bundles `client.ts` → `dist/client.js`
  and writes the real sha256 `integrity` into the manifest.

**D. Verify (the gates, in order)**
1. Type-check the new game (strict, noEmit).
2. Unit tests: `node --test games/tagverse/dist/test/game.test.js` (expect all pass).
3. Gameplay publication gate, **in the container with host networking**:
   ```bash
   docker run --rm --network host -v "$PWD":/app:ro -w /app \
     -e ARTIFACTS=/tmp/native-gameplay test-utilities \
     npm run test:gameplay -- tagverse
   ```
4. `npm run test:game-cards` (manifest conformance, players>=2, vocab).
5. Deploy + confirm live: `docker compose build web session-service` then
   `docker compose up -d --no-deps --force-recreate web session-service`; curl
   `/api/games` and the client.js URL.

## Step 6 — Known gotchas to carry in (from repo memory)

- `up -d --build` will NOT recreate unchanged services → catalog stays stale.
  Pass `--force-recreate session web` when the new game doesn't show in
  `/api/games`.
- `create_file` refuses existing files; scaffold with `create-game.mjs` then
  full-file replace.
- Manifest `integrity` must be machine-stamped; a hand value fails conformance.
- Missing the session-service `package.json` dep or `tsconfig.json` project
  reference is the most common cause of a green game folder that fails the repo
  build.

## Definition of done

`games/tagverse/` present with manifest+runtime+client+tests+README; registered in
catalog/package/tsconfig/help/browser/selection-test; builds clean; unit suite
green; `npm run test:gameplay -- tagverse` passes in the container; game appears
on the deployed `/api/games`. If the deployed check is not requested this turn,
the code + container gate are the contract, and deploy is the final optional step.

## Status at time of writing

Concepts enumerated, existing set proven via manifest ids, TagVerse selected with
rationale and rejected alternatives, and the integration/verification plan is
laid out above. Next action was Step 5A (scaffold `games/tagverse/`), starting by
reading the current `pocket-arena` and `pixel-racers` source to mirror the exact
live `GameRuntime` surface rather than working only from memory.

---

# Execution log (2026-12-21)

Completion rating: **DONE** for Signal Lost (built, integrated, all gates green).
TagVerse was abandoned mid-flight on a verified blocker (see the pivot).

## Pivot: TagVerse was already taken

On starting Step 5A the `games/tagverse/` directory **already existed** as an
untracked 518-line scaffold (src + manifest + test, no client, placeholder
`integrity`, and its own test has `possibly undefined` type errors). It is not
mine — almost certainly the partial output of the slow-model MAF eval that this
comparison doc exists to document. Per the working rules (assume untracked
changes came from the user or another run; do not clobber or revert them), I left
`games/tagverse/` completely untouched. The user then said "Select a different
game from the list," confirming the pivot.

## Re-selection: Signal Lost (concept #13)

Re-ran the same criteria against the 17 remaining unbuilt concepts:
- Headless-testable → keeps camera (6, 7, 9, 10) and audio-localisation (21, 22,
  23) games out.
- Distinct core mechanic + visual language → Signal Lost is the only concept
  whose **whole loop is a lossy channel + asymmetric knowledge**, which no built
  game on the platform exercises. It stresses the exact contract feature the
  memory notes flag as the crux of good native games: `snapshotForPlayer` per-seat
  secrecy (the secret code + raw sent tape reach only the encoder's view).
- No server persistence required; reuses the proven canvas2d authoritative shape.
- Verified `signal-lost` is absent from `games/` and the catalog before building.

## What was built

`games/signal-lost/`: `src/index.ts` (authoritative `GameRuntime`: lobby →
starting/running → scored → finished; a deterministic lossy channel
`slotDelivered(seedHash, round, slot)`; encoder-only secret; per-seat
`snapshotForPlayer`), `client/client.ts` (amber oscilloscope, canvas2d,
role-gated encoder/decoder panels inside a shadow root), `test/signal-lost.test.ts`,
`client/manifest.json`, `package.json`, `tsconfig.json`, `README.md`. Registered
in catalog.ts, session-service package.json + tsconfig reference, the
native-gameplay browser selector + scenario, and the gameplay-selection test list.
Added `scripts/bundle-one-game.mjs` (a per-game esbuild+stamp helper; see the
tagverse blocker).

## Tool-calling and completion trace

| Phase | Tool calls (approx) | Gate result |
|---|---|---|
| Reuse memory + enumerate/prove existing | ~6 reads + 2 `rg`/shell | 17 concepts confirmed unbuilt |
| Learn live contract (contracts, runtime, reference game) | ~8 reads | `GameRuntime` surface + `AuthoritativeRuntime` API nailed before authoring |
| Discover tagverse pre-exists → pivot | 1 `find` + reads | left untouched, signal-lost chosen |
| Author runtime + client + tests + 4 configs | 9 `create_file`, ~11 targeted `replace_string_in_file` fixes | typecheck clean |
| Register (5 surfaces) | 7 edits + 3 anchor reads | catalog 49 games, selection test 2/2 |
| Build + link + stamp | 5 docker `tsc -b` + `bundle-one-game.mjs` + `npm install --offline` | integrity stamped |
| Unit suite | 2 runs | **9/9 pass** |
| Container gameplay gate | ~6 runs (see debugging) | **1/1 pass** after root-cause fix |
| game-cards conformance | 1 run | **PASS org.play.signal-lost** |

Docker/test-utilities commands used exactly as the repo expects:
```bash
# unit suite (host has no node → docker node:22, repo bind-mounted)
docker run --rm -v "$PWD":/app -w /app node:22-bookworm node --test games/signal-lost/dist/test/signal-lost.test.js
# publication gate (test-utilities image, host networking, integration stack)
docker run --rm --network host -v "$PWD":/app:ro -w /app -e ARTIFACTS=/tmp/ng \
  test-utilities npm run test:gameplay -- signal-lost
# cards conformance
docker run --rm --network host -v "$PWD":/app:ro -w /app -e ARTIFACTS=/tmp/ng \
  test-utilities npm run test:game-cards
```

## The long pole: the gameplay gate (honest post-mortem)

The runtime was correct from the first unit run (9/9). The browser gameplay gate
then failed with "the encoder shows 0 secret chips", and I burned ~5 runs on
**wrong hypotheses** before the correct one:

- Stale bundle? No — but I *did* find `build-games.mjs` type-checks every native
  game and the broken untracked `games/tagverse` aborted it, so I switched to
  `tsc -b games/signal-lost` + `scripts/bundle-one-game.mjs`. Real, but not the
  gate failure.
- Role-rotation bug? Real bug, fixed, but not the gate failure.
- New workspace package not symlinked? Real (`npm install --offline` created the
  `node_modules/@play-platform/games-signal-lost` link; without it the
  session-service build threw TS2307). Real, but not the gate failure.
- A missing `dist/client.js` actually **crashed session-service on boot**
  (`clientManifest()` does `readFileSync` at startup) → looked like a
  session-creation timeout. Real trap, not the gate failure.

The **actual** root cause was in my *test scenario*, not the game: native games
render inside an **open shadow root**, and `page.evaluate(() => document.querySelectorAll(...))`
does **not** pierce shadow DOM, while Playwright's `locator()` / CSS engine does.
The decisive evidence was a breadcrumb dataset written *inside* the render branch
(`data-diagEnc="3/0"`) plus capturing the host page's own inbound WS frames
(`secret:3`, `me:0`) — data was correct on the wire and the branch ran, so the
0s had to be a read-side artifact. Fix: rewrite every scenario read to use
shadow-piercing locators; gate on production datasets the branches set
(`data-sent`, `data-delivered`, `data-role`). Saved to repo memory
(`play-platform-shadow-dom-test-pitfall-2026-12-21.md`).

Lesson for future harness-vs-copilot traces: the Copilot agent also gets local
hypotheses wrong and needs the same disambiguating probes; the difference is it
runs the cheap discriminating check (unit suite, breadcrumb dataset, WS capture)
immediately, so 6 wrong-guess runs still converge in minutes rather than blowing
a 600s budget.

## Rate of completion

Started ~13:00, all gates green by the final verification run. Of the 8 plan
surfaces, 6 landed on the first try; the two that consumed time were (a) the
tagverse discovery/pivot, and (b) the shadow-DOM test-scenario read bug — both
resolved. No outstanding work for the requested deliverable.

## Verification summary (final state)

- `npm` unit suite for signal-lost: 9/9 pass.
- Typecheck (`tsc -b`): clean for the game and session-service.
- Catalog: `org.play.signal-lost` present, players 2–8, integrity `sha256-f994…`
  (real, stamped by `bundle-one-game.mjs`); 49 games total.
- `npm run test:gameplay -- signal-lost`: **1/1 pass** in the test-utilities
  container (host-gated match, encoder-only secret, lossy channel, decoder
  reconstruction, role rotation, viewport + canvas-pixel variation).
- `npm run test:game-cards`: PASS `org.play.signal-lost`.
- gameplay-selection inventory + contracts conformance suites: green.
- `games/tagverse/`: unchanged (not authored or deleted by this run).
