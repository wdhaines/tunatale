/**
 * The UI rot guard (tunatale-xqqz.5): a test fails when its DOM shows a
 * frontend source literal that did not come from t(). See tests/ui-strings/
 * and .beads-tasks/briefs/design-xqqz5-rot-guard-2026-12.md.
 *
 * ⚠️ The verdict is a teardown returned from beforeEach, and this file is
 * listed FIRST in vite.config.ts `setupFiles`. testing-library's cleanup is
 * also a beforeEach teardown; a teardown that throws skips the ones after it,
 * and an afterEach that throws skipped cleanup too. Measured: either way, one
 * finding left the component in the document, and "Found multiple elements"
 * then failed 103 of 106 tests of one file, each waiting out a 1 s waitFor.
 * Teardowns run in reverse, so registered first the guard judges last. The
 * strings were recorded as they arrived, so cleanup emptying the body hides
 * nothing.
 */
import { beforeEach, expect, inject } from "vitest";
import { makeClassifier } from "./classify";
import { formatFindings, judge, start, stop, take } from "./guard";

const classifier = makeClassifier(inject("uiInventory"), new Set(inject("uiAllowlist")));

beforeEach(() => {
  start();
  return () => {
    const findings = judge(classifier, take());
    stop();
    if (findings.length) throw new Error(formatFindings(expect.getState().currentTestName ?? "?", findings));
  };
});
