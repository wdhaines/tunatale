/**
 * Builds the rot guard's source inventory once per vitest run and hands it to
 * every worker (tests/vitest-setup.ts reads it with `inject`). tunatale-xqqz.5.
 */
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { TestProject } from "vitest/node";
import { buildInventory, readAllowlist, type Inventory } from "./inventory";

declare module "vitest" {
  export interface ProvidedContext {
    uiInventory: Inventory;
    uiAllowlist: string[];
  }
}

const FRONTEND = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

export default function setup(project: TestProject): void {
  const allow = readAllowlist(join(FRONTEND, "tests", "ui-strings-allowlist.txt")).map((a) => a.literal);
  project.provide("uiAllowlist", allow);
  project.provide("uiInventory", buildInventory(FRONTEND, new Set(allow)));
}
