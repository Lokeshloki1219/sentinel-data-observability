// shortcut: Sentinel isn't on PyPI yet, so every install command points at GitHub.
// At the v0.1.0 release, return `pip install "sentinel-observability[extra]"` here and in the docs.
export const REPO_PIP = "git+https://github.com/Lokeshloki1219/sentinel-data-observability";
export const pipInstall = (extra?: string) =>
  `pip install "sentinel-observability${extra ? `[${extra}]` : ""} @ ${REPO_PIP}"`;
