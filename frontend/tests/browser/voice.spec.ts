import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import type { Trace } from "../../src/protocol";

declare global {
  interface Window {
    feedChefTalk: (clip: string) => Promise<number>;
    inputReleased: () => boolean;
    chefVadEvents: number[];
  }
}

const names = [
  "start",
  "jump",
  "butter",
  "repeat",
  "where",
  "flour",
  "milk",
  "oatmeal",
  "ambiguous",
  "next",
];

async function supplyVoiceSamples(page: Page) {
  const clips = Object.fromEntries(
    names.map((id) => [
      id,
      readFileSync(
        new URL(`../../../.cheftalk/samples/${id}.wav`, import.meta.url),
      ).toString("base64"),
    ]),
  );
  await page.addInitScript((samples) => {
    window.chefVadEvents = [];
    const NativeWebSocket = window.WebSocket;
    window.WebSocket = class extends NativeWebSocket {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols);
        this.addEventListener("message", ({ data }) => {
          if (typeof data !== "string") return;
          const record = JSON.parse(data);
          if (record.type === "trace" && record.record.event === "vad_start") {
            window.chefVadEvents.push(performance.now());
          }
        });
      }
    };
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      configurable: true,
      value: async () => {
        const context = new AudioContext({ sampleRate: 48000 });
        await context.resume();
        const output = context.createMediaStreamDestination();
        const track = output.stream.getAudioTracks()[0];
        window.inputReleased = () => track.readyState === "ended";
        window.feedChefTalk = async (name) => {
          const data = Uint8Array.from(atob(samples[name]), (value) =>
            value.charCodeAt(0),
          );
          const buffer = await context.decodeAudioData(data.buffer);
          const source = context.createBufferSource();
          source.buffer = buffer;
          source.connect(output);
          const values = buffer.getChannelData(0);
          const hop = Math.round(buffer.sampleRate * 0.01);
          let first = 0;
          for (; first < values.length; first += hop) {
            let squared = 0;
            for (
              let offset = first;
              offset < Math.min(first + hop, values.length);
              offset++
            ) {
              squared += values[offset] ** 2;
            }
            if (Math.sqrt(squared / hop) > 0.017) break;
          }
          source.start(context.currentTime + 0.05);
          source.onended = () => source.disconnect();
          return performance.now() + 50 + (first / buffer.sampleRate) * 1000;
        };
        return output.stream;
      },
    });
  }, clips);
}

test("real local models through browser audio, tools, reconnect, and clear memory", async ({
  page,
}) => {
  const server: { record: Trace; received: number }[] = [];
  const browserErrors: string[] = [];
  const stops: { turn: number; reason: string }[] = [];
  const audio = new Map<number, number>();
  const playbackRates = new Set<number>();
  const onsets: number[] = [];
  const speakers: Record<string, number>[] = [];
  const snapshotMs: number[] = [];
  const start = performance.now();
  let dropAt = 0;
  const reconnectMs: number[] = [];
  page.on("pageerror", (error) => browserErrors.push(error.message));
  page.on("websocket", (socket) =>
    socket.on("framereceived", ({ payload }) => {
      if (typeof payload !== "string") {
        const turn = payload.readUInt32LE(8);
        playbackRates.add(payload.readUInt32LE(20));
        audio.set(turn, (audio.get(turn) ?? 0) + 1);
        return;
      }
      const event = JSON.parse(payload);
      if (event.type === "trace")
        server.push({
          record: event.record,
          received: performance.now() - start,
        });
      if (event.type === "stop")
        stops.push({ turn: event.turn, reason: event.reason });
      if (event.type === "ready" && dropAt)
        reconnectMs.push(performance.now() - dropAt);
    }),
  );
  await supplyVoiceSamples(page);
  await page.goto("/");
  await page.getByText("Developer tools", { exact: true }).click();
  await page.getByRole("button", { name: "Start session" }).click();
  await expect(
    page.getByRole("button", { name: "Drop WebSocket once" }),
  ).toBeEnabled({ timeout: 15000 });

  const feed = async (clip: string, count: number) => {
    await page
      .evaluate((id) => window.feedChefTalk(id), clip)
      .then(async (expectedOnset) => {
        const results = page
          .locator(".trace div")
          .filter({ hasText: "vad_start" });
        await expect(results).toHaveCount(count, { timeout: 9000 });
        const received = await page.evaluate(
          (index) => window.chefVadEvents[index],
          count - 1,
        );
        onsets.push(Math.round(received - expectedOnset));
      });
  };

  await feed("start", 1);
  await expect(
    page.getByText("Mix the dry ingredients", { exact: true }),
  ).toBeVisible({ timeout: 15000 });
  await expect(
    page.locator(".trace").getByText("first_audio_scheduled", { exact: true }),
  ).toHaveCount(1, { timeout: 15000 });
  await feed("jump", 2);
  await expect(page.locator("[aria-current=step]")).toContainText(
    "Make the batter",
    { timeout: 15000 },
  );
  await expect(page.locator(".message.assistant").first()).toContainText(
    "Interrupted",
  );
  await expect
    .poll(() =>
      stops.some(({ turn, reason }) => turn === 1 && reason === "barge_in"),
    )
    .toBe(true);

  await page.getByRole("switch", { name: "Remember recipe progress" }).click();
  await expect(
    page.getByRole("switch", { name: "Remember recipe progress" }),
  ).toBeChecked();
  await feed("butter", 3);
  await expect(
    page.locator(".trace").getByText("tool_started", { exact: true }),
  ).toBeVisible({ timeout: 15000 });
  await feed("repeat", 4);
  await expect(
    page.locator(".trace").getByText("stale_tool_suppressed", { exact: true }),
  ).toBeVisible({ timeout: 14000 });
  expect(audio.get(3) ?? 0).toBe(0);
  await expect(
    page.getByText("neutral oil in the batter", { exact: false }),
  ).toHaveCount(0);
  await expect.poll(() => audio.get(4) ?? 0).toBeGreaterThan(0);

  dropAt = performance.now();
  await page.getByRole("button", { name: "Drop WebSocket once" }).click();
  await expect(
    page.getByText("Reconnected. Recipe progress restored."),
  ).toBeVisible({ timeout: 15000 });
  await expect(page.locator("[aria-current=step]")).toContainText(
    "Make the batter",
  );
  await feed("where", 5);
  await expect(page.locator('.message.assistant[data-turn="5"]')).toContainText(
    "We're on step 2.",
    { timeout: 15000 },
  );
  await feed("flour", 6);
  await expect(page.locator('.message.assistant[data-turn="6"]')).toContainText(
    "1 cup of all-purpose flour",
    { timeout: 15000 },
  );
  await expect
    .poll(
      () =>
        server.some(
          ({ record }) => record.event === "reply_played" && record.turn === 6,
        ),
      {
        timeout: 15000,
      },
    )
    .toBe(true);
  await feed("milk", 7);
  await expect(page.locator('.message.assistant[data-turn="7"]')).toContainText(
    "1 cup of milk",
    { timeout: 15000 },
  );
  await feed("ambiguous", 8);
  await expect(page.locator('.message.assistant[data-turn="8"]')).toContainText(
    "Which recipe, step, or ingredient",
    { timeout: 15000 },
  );
  await expect(page.locator("[aria-current=step]")).toContainText(
    "Make the batter",
  );
  await feed("oatmeal", 9);
  await expect(
    page.getByRole("heading", { name: "Cinnamon oatmeal" }),
  ).toBeVisible({ timeout: 15000 });

  await expect
    .poll(
      () =>
        server.some(
          ({ record }) => record.event === "reply_played" && record.turn === 9,
        ),
      { timeout: 19000 },
    )
    .toBe(true);
  expect([...playbackRates]).toEqual([24000]);
  await feed("next", 10);
  await expect(page.locator("[aria-current=step]")).toContainText(
    "Simmer the oats",
    {
      timeout: 15000,
    },
  );

  const trace = await page.locator(".trace").innerText();
  for (const line of trace.split("\n")) {
    const metric = line.match(
      /(voice_end_to_scheduled_ms|handler_ms|connect_to_snapshot_ms)=(\d+(?:\.\d+)?)/,
    );
    if (!metric) continue;
    const [, key, value] = metric;
    if (key === "connect_to_snapshot_ms") snapshotMs.push(Number(value));
    else speakers.push({ [key]: Number(value) });
  }
  console.log(
    "BROWSER_EVIDENCE",
    JSON.stringify({
      onsets,
      snapshotMs,
      reconnectMs,
      playback: speakers,
      audioChunksByTurn: [...audio],
      stops,
      server: server.filter(({ record }) =>
        [
          "vad_start",
          "vad_endpoint",
          "stt_finished",
          "intent_selected",
          "first_audio_produced",
          "stale_tool_suppressed",
          "checkpoint_restored",
          "stop_ack",
        ].includes(record.event),
      ),
    }),
  );

  await page.getByRole("button", { name: "Clear memory" }).click();
  await expect(
    page.getByRole("heading", { name: "What are we cooking?" }),
  ).toBeVisible();
  await expect(
    page.getByRole("switch", { name: "Remember recipe progress" }),
  ).not.toBeChecked();
  await expect(page.locator(".message")).toHaveCount(0);
  await feed("where", 11);
  await expect(
    page.locator('.message.assistant[data-turn="11"]'),
  ).toContainText("haven't started a recipe", { timeout: 15000 });
  await page.getByRole("button", { name: "Mute mic" }).click();
  await expect(page.getByRole("button", { name: "Unmute mic" })).toBeVisible();
  await page.getByRole("button", { name: "End session" }).click();
  await expect
    .poll(() => page.evaluate(() => window.inputReleased()))
    .toBe(true);
  expect(browserErrors).toEqual([]);
});
