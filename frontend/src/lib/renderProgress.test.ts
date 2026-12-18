import { test } from "node:test";
import assert from "node:assert/strict";
import { renderProgress } from "./renderProgress.ts";

const base = { index: 5, steps: 5, step: "ROI video" };

test("nothing exporting -> null (the run is ready to move)", () => {
  assert.equal(renderProgress(null), null);
  assert.equal(renderProgress(undefined), null);
});

test("frame-counted step: percent and time left from the rate so far", () => {
  // 500 of 2000 frames in 60 s -> 1500 left at 500/min -> 3 min
  const r = renderProgress({ ...base, done: 500, total: 2000, elapsed_s: 60 })!;
  assert.equal(r.pct, 25);
  assert.equal(r.label, "step 5 of 5: rendering ROI video, 25%");
  assert.equal(r.eta, "about 3 min left");
});

test("short remainders read in seconds, long ones in hours and minutes", () => {
  assert.equal(renderProgress({ ...base, done: 900, total: 1000, elapsed_s: 90 })!.eta, "about 10 s left");
  assert.equal(renderProgress({ ...base, done: 100, total: 1000, elapsed_s: 600 })!.eta, "about 1 h 30 min left");
});

test("no frame count yet: no percent, no guess at the time", () => {
  const r = renderProgress({ step: "run summary", index: 3, steps: 5, done: 0, total: 0, elapsed_s: 4 })!;
  assert.equal(r.pct, null);
  assert.equal(r.label, "step 3 of 5: run summary");
  assert.equal(r.eta, null);
});
