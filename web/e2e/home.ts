import { tmpdir } from "node:os";
import { join } from "node:path";

/** The scratch home the server runs on, never the real one. seed.py copies the server's output to data/server.out there. */
export const HOME = join(tmpdir(), "sentinel-e2e");
export const PORT = 8611;
/** The Python that has sentinel installed (CI: the one on PATH; locally set SENTINEL_E2E_PYTHON to the venv). */
export const PYTHON = process.env.SENTINEL_E2E_PYTHON ?? "python";
