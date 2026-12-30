import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

const venv = fileURLToPath(new URL("../../.venv/bin/python", import.meta.url));

// El de .venv o, sin él (CI, copias de trabajo de git), el que diga E2E_PYTHON
export const PYTHON = process.env.E2E_PYTHON || (existsSync(venv) ? venv : "python");
