// `npm run lint` in web/ uses this file for the scripts outside web/.
import { join } from "node:path";

import shared, { includeIgnoreFile } from "./web/eslint.config.js";

export default [
  includeIgnoreFile(join(import.meta.dirname, ".gitignore")),
  { ignores: ["web/"] },
  ...shared,
];
