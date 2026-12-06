import { expect, test } from "@playwright/test";
import { MouthToEarTracker } from "../lib/latency";

// Pure unit tests (no browser): the mouth-to-ear latency tracker.
const quiet = 0.001;
const voice = 0.08;

function speak(t: MouthToEarTracker, from: number, to: number, agentAudible = false): void {
  for (let now = from; now <= to; now += 50) t.onLevel(voice, now, agentAudible);
  t.onLevel(quiet, to + 50, agentAudible);
}

test("measures from the last voiced frame to the answer being audible", () => {
  const t = new MouthToEarTracker();
  speak(t, 1000, 2500);
  expect(t.onPlaybackStart(3300)).toBe(800);
});

test("greeting and jitter-underrun resumes are not measured", () => {
  const t = new MouthToEarTracker();
  expect(t.onPlaybackStart(500)).toBeNull(); // greeting: the user has not said anything yet
  speak(t, 1000, 2000);
  expect(t.onPlaybackStart(2600)).toBe(600);
  expect(t.onPlaybackStart(3400)).toBeNull(); // playback resumed after an underrun: same answer
});

test("a single click or pop is not speech", () => {
  const t = new MouthToEarTracker();
  t.onLevel(voice, 1000, false);
  t.onLevel(quiet, 1050, false);
  expect(t.onPlaybackStart(1800)).toBeNull();
});

test("while the agent is audible, only a sustained voice counts (barge-in, not echo)", () => {
  const t = new MouthToEarTracker();
  speak(t, 0, 100, true); // 3 frames of leaked echo
  expect(t.onPlaybackStart(900)).toBeNull();
  speak(t, 1000, 1600, true); // a real barge-in
  t.onFlush();
  expect(t.onPlaybackStart(2300)).toBe(700);
});

test("typed and tapped turns are measured from the send", () => {
  const t = new MouthToEarTracker();
  t.onInput(10_000);
  expect(t.onPlaybackStart(10_950)).toBe(950);
});

test("implausible values are dropped", () => {
  const t = new MouthToEarTracker();
  t.onInput(1000);
  expect(t.onPlaybackStart(900)).toBeNull();
  t.onInput(1000);
  expect(t.onPlaybackStart(1000 + 60_000)).toBeNull();
});
