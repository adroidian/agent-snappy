/**
 * Agent Snappy 95 — Theme & Persona Module
 * The Ugly Sweater is our flagship default brand. Future skins plug into THEMES
 * without touching workshop logic. See ROADMAP.md.
 */
(function (global) {
  const UGLY_SWEATER_KNIT =
    "url('data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIyNDAiIGhlaWdodD0iMTkyIiB2aWV3Qm94PSIwIDAgNjAgNDgiPjxkZWZzPjxwYXRoIGlkPSJoIiBkPSJNLTktNmgydi0yaDV2MmgydjJoMXYtMmgydi0yaDV2MmgydjdoLTJ2MmgtMnYyaC0ydjJoLTJ2MmgtM1Y3aC0yVjVoLTJWM2gtMlYxaC0yeiIvPjxwYXR0ZXJuIGlkPSJrIiB3aWR0aD0iMSIgaGVpZ2h0PSIxIiBwYXR0ZXJuVW5pdHM9InVzZXJTcGFjZU9uVXNlIj48cGF0aCBkPSJNMCAwTC41IC44NSAxIDAiIHN0cm9rZT0iIzM3MDYzNSIgb3BhY2l0eT0iLjMzIiBmaWxsPSJub25lIiBzdHJva2Utd2lkdGg9Ii4yMyIvPjwvcGF0dGVybj48ZyBpZD0icGFpciI+PHVzZSBocmVmPSIjaCIgZmlsbD0iI2ZmMjU4YiIgc3Ryb2tlPSIjMzYxMTNjIiBzdHJva2Utd2lkdGg9IjEuNiIvPjx1c2UgaHJlZj0iI2giIHRyYW5zZm9ybT0ic2NhbGUoLjU0KSIgZmlsbD0iI2JhZmYxZSIvPjxwYXRoIGZpbGw9IiNmZmY3Y2IiIGQ9Ik0tNy01aDR2MWgtM3YyaC0xeiIvPjwvZz48ZyBpZD0icm93Ij48dXNlIGhyZWY9IiNwYWlyIiB4PSIxNSIvPjx1c2UgaHJlZj0iI3BhaXIiIHg9IjQ1Ii8+PC9nPjwvZGVmcz48cGF0aCBmaWxsPSIjYThmYTI0IiBkPSJNMCAwaDYwdjI0SDB6Ii8+PHBhdGggZmlsbD0iI2ZmMzU5ZiIgZD0iTTAgMjRoNjB2MjRIMHoiLz48dXNlIGhyZWY9IiNyb3ciIHk9IjEyIi8+PGcgdHJhbnNmb3JtPSJ0cmFuc2xhdGUoMCAzNikiIGZpbGw9IiNhZmZmMjUiIHN0cm9rZT0iIzM2MTEzYyIgc3Ryb2tlLXdpZHRoPSIxLjYiPjx1c2UgaHJlZj0iI2giLz48dXNlIGhyZWY9IiNoIiB4PSIzMCIvPjx1c2UgaHJlZj0iI2giIHg9IjYwIi8+PC9nPjxnIHRyYW5zZm9ybT0idHJhbnNsYXRlKDAgMzYpIHNjYWxlKC41NCkiIGZpbGw9IiNmZjI1OGIiPjx1c2UgaHJlZj0iI2giLz48dXNlIGhyZWY9IiNoIiB4PSI1NS41NTU2Ii8+PHVzZSBocmVmPSIjaCIgeD0iMTExLjExMSIvPjwvZz48cGF0aCBmaWxsPSIjZmZmM2M5IiBkPSJNMCAyMmg2MHY0SDB6TTAgMGg2MHYySDB6TTAgNDZoNjB2MkgweiIvPjxwYXRoIHN0cm9rZT0iIzE2MjY0MiIgc3Ryb2tlLXdpZHRoPSIyIiBzdHJva2UtZGFzaGFycmF5PSIyIDIiIGQ9Ik0wIDI0SDYwTTAgMUg2ME0wIDQ3SDYwIi8+PHBhdGggZmlsbD0idXJsKCNrKSIgZD0iTTAgMGg2MHY0OEgweiIvPjwvc3ZnPg==')";

  const THEMES = {
    "ugly-sweater": {
      id: "ugly-sweater",
      label: "Ugly Sweater 95 (Default)",
      colors: {
        "--navy": "#102644",
        "--pink": "#ff449a",
        "--lime": "#a8fa46",
        "--cream": "#fff2cf",
        "--teal": "#03735e",
        "--silver": "#dedfd8",
        "--ink": "#182e3b",
      },
      fontFamily: "Tahoma,Verdana,sans-serif",
      frameArt: UGLY_SWEATER_KNIT,
      persona: {
        title: "Agent Snappy 95",
        defaultOwner: "sire",
        greeting: "At your royal service, sire.",
      },
    },
  };

  function applyTheme(name) {
    const theme = THEMES[name] || THEMES["ugly-sweater"];
    const root = document.documentElement;
    if (!root) return theme;
    for (const [k, v] of Object.entries(theme.colors)) {
      root.style.setProperty(k, v);
    }
    if (theme.frameArt) root.style.setProperty("--knit", theme.frameArt);
    if (theme.fontFamily) root.style.fontFamily = theme.fontFamily;
    root.dataset.snappyTheme = theme.id;
    return theme;
  }

  global.SNAPPY_THEMES = THEMES;
  global.applySnappyTheme = applyTheme;

  if (typeof document !== "undefined") {
    fetch("/api/theme")
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (j && j.theme) applyTheme(j.theme);
      })
      .catch(() => {});
  }
})(typeof window !== "undefined" ? window : globalThis);
