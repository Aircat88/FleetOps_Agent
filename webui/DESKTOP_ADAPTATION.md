# Desktop development adaptation

The Electron development shell loads the same Vite URL and therefore the same
React components, CSS, fonts, icons, and state logic as the browser. Start the
Gateway and Vite server, then run `npm run desktop:dev`.

Allowed differences are the operating-system title bar, window border,
scrollbar rendering, and DPI rounding at fractional scale factors. Content
layout, messages, composer, sidebar, activity timeline, and theme colors are
not allowed to diverge. Production must serve the same `fleetops/webui/dist`
assets over a controlled local HTTP origin; `file://` is not supported.

`BrowserWindow` uses `useContentSize: true`, so its configured `1280x800`
matches the Playwright content viewport rather than including the Windows
title bar and borders. The minimum content width remains 390 pixels.

## Phase 7.2 verification

The production bundle was checked at `1280x800`, `1440x900`, and `390x844`.
The stable screenshots have no horizontal document overflow, clipped controls,
or text overlap. Browser and Electron load the same HTTP bundle and render with
the same local `Noto Sans SC Variable` font, CSS tokens, icons, and React tree.

The Windows verification host reported `devicePixelRatio = 1.5`. Fractional
pixel rounding and native title-bar/border dimensions are therefore expected
to differ from a DPR 1 Playwright screenshot. The only accepted differences
are the native title bar, window border, scrollbar rasterization, and at most
one physical pixel of fractional-DPI rounding. Component positions, wrapping,
colors, messages, activity rows, sidebar, and composer state are not accepted
differences.
