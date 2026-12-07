import { expect, test } from "vitest";
import {
  CaptureCredits,
  capturePacket,
  HEADER_SIZE,
  MAX_PLAYBACK_NODES,
  parseChunk,
  Playback,
  Resampler,
  WINDOW,
  WORKLET_CREDITS,
  type Chunk,
} from "../../src/audio";

function frames(rate: number, blocks: number[]) {
  const source = new Resampler(rate);
  const result: ArrayBuffer[] = [];
  let offset = 0;
  for (const size of blocks) {
    for (let index = 0; index < size; index++) {
      source.push(Math.sin((offset++ / rate) * Math.PI * 1400), (pcm) =>
        result.push(pcm),
      );
    }
  }
  return result.map((frame) => Array.from(new Int16Array(frame)));
}

test.each([16000, 44100, 48000])(
  "resampling at %i Hz is partition independent",
  (rate) => {
    const blocks = Array.from({ length: Math.floor(rate / 128) }, () => 128);
    blocks.push(rate % 128);
    const actual = frames(rate, blocks);
    expect(actual).toEqual(frames(rate, [rate]));
    expect(actual).toHaveLength(31);
    const signal = actual.flat();
    expect(signal[0]).toBeGreaterThanOrEqual(0);
    expect(signal.some((sample) => sample > 30000)).toBe(true);
  },
);

test("capture packet carries version, sequence, and little-endian samples", () => {
  const pcm = new ArrayBuffer(WINDOW * 2);
  new DataView(pcm).setInt16(0, -32590, true);
  const frame = capturePacket(35, 99, pcm);
  const data = new DataView(frame);
  expect(data.getUint16(0)).toBe(0x4354);
  expect(data.getUint16(2)).toBe(0x0101);
  expect(data.getUint32(4, true)).toBe(35);
  expect(data.getUint32(16, true)).toBe(99);
  expect(data.getInt16(HEADER_SIZE, true)).toBe(-32590);
  expect(() => capturePacket(1, 0, new ArrayBuffer(3))).toThrow();
  expect(parseChunk(frame)).toBeNull();
});

test("worklet has a fixed credit ceiling and can recover when drained", () => {
  const credits = new CaptureCredits();
  for (let index = 0; index < WORKLET_CREDITS; index++)
    expect(credits.reserve()).toBe(true);
  expect(credits.reserve()).toBe(false);
  credits.acknowledge();
  expect(credits.reserve()).toBe(true);
  expect(credits.pending).toBe(WORKLET_CREDITS);
});

class Node {
  buffer: { duration: number } | null = null;
  onended: (() => void) | null = null;
  stopped = false;
  connect() {}
  disconnect() {}
  start() {}
  stop() {
    this.stopped = true;
  }
}

function speaker() {
  const nodes: Node[] = [];
  const context = {
    currentTime: 0,
    state: "running",
    destination: {},
    createBuffer: (_: number, length: number, rate: number) => ({
      getChannelData: () => new Float32Array(length),
      duration: length / rate,
    }),
    createBufferSource: () => {
      const node = new Node();
      nodes.push(node);
      return node;
    },
  } as unknown as AudioContext;
  const completed: number[] = [],
    rejected: number[] = [],
    dropped: number[] = [];
  const playback = new Playback(
    context,
    (tag) => completed.push(tag.turn),
    (tag) => rejected.push(tag.turn),
    () => {},
    (tag) => dropped.push(tag.turn),
  );
  return { nodes, playback, completed, rejected, dropped };
}

function chunk(turn: number, generation = 1, sequence = 0): Chunk {
  return {
    turn,
    utterance: turn,
    generation,
    sequence,
    rate: 24000,
    samples: new Int16Array(8),
  };
}

test("audio tagged with interrupted and replaced connections never reschedules", () => {
  const { nodes, playback, completed, dropped } = speaker();
  const old = chunk(1);
  playback.begin(old);
  playback.push(old);
  playback.stopIf(old);
  expect(nodes[0].stopped).toBe(true);
  playback.push(chunk(1, 1, 1));
  const latest = chunk(1, 2);
  playback.begin(latest);
  playback.push(old);
  playback.push(latest);
  playback.push(latest);
  expect(nodes).toHaveLength(2);
  expect(dropped).toEqual([1, 1]);
  playback.end(latest, 1);
  nodes[1].onended?.();
  expect(completed).toEqual([1]);
});

test("playback fails closed when a chunk disappears or the node budget fills", () => {
  const { nodes, playback, rejected } = speaker();
  playback.begin(chunk(1));
  playback.push(chunk(1, 1, 1));
  expect(rejected).toEqual([1]);
  playback.begin(chunk(2));
  for (let index = 0; index <= MAX_PLAYBACK_NODES; index++)
    playback.push(chunk(2, 1, index));
  expect(rejected).toEqual([1, 2]);
  expect(nodes).toHaveLength(MAX_PLAYBACK_NODES);
  expect(nodes.every((node) => node.stopped)).toBe(true);
});
