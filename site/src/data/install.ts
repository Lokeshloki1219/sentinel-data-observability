export const pipInstall = (extra?: string) => `pip install "sentinel-observability${extra ? `[${extra}]` : ""}"`;
