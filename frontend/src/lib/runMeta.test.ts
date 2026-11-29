import { test } from "node:test";
import assert from "node:assert/strict";
import { irFormatLabel, runSize } from "./runMeta.ts";

test("run size never reads 0 MB for a small run", () => {
  assert.equal(runSize(0), "0 MB");
  assert.equal(runSize(300_000), "<1 MB");
  assert.equal(runSize(42_000_000), "42 MB");
  assert.equal(runSize(11_046_825_587), "11.05 GB");
});

test("IR formats read as their temperature step", () => {
  // the IR formats the backend camera code uses (grep flir_research_interface for TemperatureLinear)
  assert.equal(irFormatLabel("TemperatureLinear10mK"), "0.01 °C steps");
  assert.equal(irFormatLabel("TemperatureLinear100mK"), "0.1 °C steps");
  assert.equal(irFormatLabel("Radiometric"), "radiometric");
});
