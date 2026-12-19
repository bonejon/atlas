# Surface brief: Atlas window (gui.html)

Scope: the whole Atlas window: main screen, agents and history drawers, settings, phone layout.
Mode: Operate. Audience: Jon, at his Mac at home (desk and sofa, day and evening), often hands-free
across the room; sometimes on his phone. Job: talk to Atlas, read replies at a glance, keep an eye
on background agents. Constraints: every existing feature and behaviour stays; plain HTML/CSS/JS in
one file; runs in WKWebView and mobile Safari; follows macOS light/dark.

Critique inputs: F1–F10 from the 12 Dec 2026 critique (26/40). User priorities: type and colour,
accessibility, agents panel and phone. Scope: all P1 + P2.

## Direction contract

THESIS: Atlas is a calm companion you glance at from across the room, like a planted tank in the
corner. It refuses the glowing sci-fi HUD (navy, cyan glow, spaced mono capitals) and its opposite,
the grey chatbot clone.

OWN-WORLD: Dark: green-black water ground, mid-water panels a step lighter, pale stem-green text,
moss-grey secondary text, leaf green for action and listening, warm lamp amber only for "needs you"
(paused, warnings, held work), coral for errors. Light: pale sea-glass ground, white panels with a
green tint, deep plant-green text, darker leaf and lamp. One rounded system sans (SF Pro Rounded);
mono only for code and tool output. Soft 12px corners, depth by water layers (darker = deeper), no
glow halos, no glass. Agents carry natural hues (leaf, moss, teal, coral, gold, slate, rust).

STORY: Jon speaks or types; sees the reply large in the middle; glances at the ripple to know whether
Atlas is listening, thinking or speaking; sees each background job as one line with its progress;
opens Agents for the detail.

FIRST VIEWPORT: Header: Atlas mark and name, model chip, Agents / History / Settings. Body: a
centred conversation column (max 760px) with the ripple status strip at its top (ripple, state word,
hint) and the composer dock at the bottom (Talk, Hands-free, Voice, Stop, wake switch, message box).
Right: a 320px Background work panel listing runs newest first; on a phone it becomes a one-line bar.

FORM: Planted tank, chosen by the user from three directions; seed: none (pinned) — "Planted tank:
like looking into a calm planted aquarium at night: deep green-black, leaf green and soft warm
light. The orb becomes a slow ripple of light." (concept-seed could not run: the skill's scripts are
blocked in this environment.) Signature move: the status ripple — slow rings of light that breathe
when idle, open outward when listening, follow the voice when speaking, and drift when thinking.

FINISH: "unreviewed and undocumented is unfinished; this build ends with the finish review, the
verdict, DESIGN.md, and every shipping raster carrying its provenance"
