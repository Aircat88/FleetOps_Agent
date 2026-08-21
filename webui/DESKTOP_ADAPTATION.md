# Desktop development adaptation

The Electron development shell loads the same Vite URL and therefore the same
React components, CSS, fonts, icons, and state logic as the browser. Start the
Gateway and Vite server, then run `npm run desktop:dev`.

Allowed differences are the operating-system title bar, window border,
scrollbar rendering, and DPI rounding at fractional scale factors. Content
layout, messages, composer, sidebar, activity timeline, and theme colors are
not allowed to diverge. Production must serve the same `fleetops/webui/dist`
assets over a controlled local HTTP origin; `file://` is not supported.
