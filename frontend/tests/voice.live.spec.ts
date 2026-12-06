import path from "node:path";
import { expect, test } from "@playwright/test";

/**
 * Voice regression test through the real UI, a real browser audio pipeline and real Gemini Live.
 *
 * Chromium's fake capture device plays tests/fixtures/balance_question_16k.wav as the microphone
 * once (%noloop): 9 s of silence (the greeting plays first), "How many casual leaves do I have left?", silence. It checks the whole path:
 * greeting is spoken, the question is heard verbatim, the balance tool runs and the answer is spoken
 * within the latency budget, with no playback flush (cut-off) on the way.
 *
 * Needs a running stack with Gemini credentials, so it is opt-in: VOICE_E2E=1 npx playwright test voice
 */
const FIXTURE = path.join(__dirname, "fixtures", "balance_question_16k.wav");
const TTFA_BUDGET_MS = 1500;
// What the user waits: includes the 500 ms of silence the server VAD needs to end the turn, the
// network back, the 80 ms prebuffer and the output device. Measured locally: about 1.5 s.
const MOUTH_TO_EAR_BUDGET_MS = 2500;

test.skip(!process.env.VOICE_E2E, "set VOICE_E2E=1 with the backend (Gemini) and frontend running");
test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
      `--use-file-for-fake-audio-capture=${FIXTURE}%noloop`, "--autoplay-policy=no-user-gesture-required"],
  },
});

test("spoken balance question is heard and answered", async ({ page }) => {
  test.setTimeout(90_000);
  const events: Record<string, unknown>[] = [];
  const clientLatency: number[] = [];
  let agentAudioBytes = 0;
  page.on("websocket", (ws) => {
    ws.on("framesent", (f) => {
      if (typeof f.payload !== "string") return;
      const e = JSON.parse(f.payload) as { type?: string; ms?: number };
      if (e.type === "client_latency") clientLatency.push(Number(e.ms));
    });
    ws.on("framereceived", (f) => {
      if (typeof f.payload === "string") events.push(JSON.parse(f.payload));
      else agentAudioBytes += f.payload.length;
    });
  });
  await page.addInitScript(() => {
    // Count playback flushes (the client's barge-in path): an unexpected one means audio was cut off.
    const w = window as unknown as { __flushes: number };
    w.__flushes = 0;
    const post = MessagePort.prototype.postMessage as (this: MessagePort, ...a: unknown[]) => void;
    (MessagePort.prototype as { postMessage: (...a: unknown[]) => void }).postMessage = function (
      this: MessagePort, ...a: unknown[]
    ) {
      if ((a[0] as { type?: string })?.type === "flush") w.__flushes++;
      return post.apply(this, a);
    };
  });

  await page.goto("/");
  await page.getByRole("button", { name: /Priya Reddy/ }).click();
  await page.waitForURL("**/voice");
  await page.getByRole("button", { name: "Start voice session" }).click();
  // First use in this browser: the privacy notice comes before the microphone opens.
  const notice = page.getByRole("dialog");
  await notice.getByRole("button", { name: "English" }).click();
  await expect(notice).toContainText("AI assistant");
  await notice.getByRole("button", { name: "Start talking" }).click();

  const heard = () => events.find((e) => e.type === "transcript" && e.role === "user");
  await expect.poll(heard, { timeout: 45_000 }).toBeTruthy();
  expect(String(heard()?.text)).toMatch(/casual leaves?/i);

  await expect
    .poll(() => events.filter((e) => e.type === "turn_complete").length, { timeout: 30_000 })
    .toBeGreaterThanOrEqual(2); // greeting + answer
  const latency = events.find((e) => e.type === "latency");
  expect(Number(latency?.ttfa_ms)).toBeLessThan(TTFA_BUDGET_MS);
  expect(events.some((e) => e.type === "timeline" && e.kind === "tool" && e.status === "ok")).toBe(true);
  expect(events.some((e) => e.type === "interrupted")).toBe(false);
  expect(await page.evaluate(() => (window as unknown as { __flushes: number }).__flushes)).toBe(0);
  expect(agentAudioBytes).toBeGreaterThan(24_000 * 2 * 3); // > 3 s of speech
  // Browser-measured mouth-to-ear latency for the answer (not the greeting): reported once, and it
  // includes what the server number cannot see (network, prebuffer, output device), so it is larger.
  expect(clientLatency).toHaveLength(1);
  expect(clientLatency[0]).toBeGreaterThan(Number(latency?.ttfa_ms));
  expect(clientLatency[0]).toBeLessThan(MOUTH_TO_EAR_BUDGET_MS);
  await expect(page.getByText("until you heard it")).toBeVisible();
});
