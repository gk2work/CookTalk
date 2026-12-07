export const INPUT_RATE = 16000;
export const WINDOW = 512;
export const HEADER_SIZE = 24;
export const WORKLET_CREDITS = 8;
export const SOCKET_HIGH_WATER = 24 * 1024;
export const MAX_PLAYBACK_SECONDS = 24;
export const MAX_PLAYBACK_NODES = 300;

export type AudioTag = { generation: number; turn: number; utterance: number };
export type Chunk = AudioTag & {
  sequence: number;
  rate: number;
  samples: Int16Array;
};

export function capturePacket(
  generation: number,
  sequence: number,
  pcm: ArrayBuffer,
) {
  if (pcm.byteLength !== WINDOW * 2)
    throw new RangeError("Invalid microphone frame size");
  const packet = new ArrayBuffer(HEADER_SIZE + pcm.byteLength);
  const header = new DataView(packet);
  header.setUint8(0, 0x43);
  header.setUint8(1, 0x54);
  header.setUint8(2, 1);
  header.setUint8(3, 1);
  header.setUint32(4, generation, true);
  header.setUint32(16, sequence, true);
  header.setUint32(20, INPUT_RATE, true);
  new Uint8Array(packet, HEADER_SIZE).set(new Uint8Array(pcm));
  return packet;
}

export function parseChunk(packet: ArrayBuffer): Chunk | null {
  const size = packet.byteLength - HEADER_SIZE;
  if (size <= 0 || size > 4096 || size % 2) return null;
  const data = new DataView(packet);
  if (
    data.getUint8(0) !== 0x43 ||
    data.getUint8(1) !== 0x54 ||
    data.getUint8(2) !== 1 ||
    data.getUint8(3) !== 2
  )
    return null;
  const rate = data.getUint32(20, true);
  if (rate < 8000 || rate > 48000) return null;
  const samples = new Int16Array(size / 2);
  for (let index = 0; index < samples.length; index++) {
    samples[index] = data.getInt16(HEADER_SIZE + index * 2, true);
  }
  return {
    generation: data.getUint32(4, true),
    turn: data.getUint32(8, true),
    utterance: data.getUint32(12, true),
    sequence: data.getUint32(16, true),
    rate,
    samples,
  };
}

/** Area-average resampler. The fractional interval and PCM frame survive worklet blocks. */
export class Resampler {
  private remaining: number;
  private accumulated = 0;
  private cursor = 0;
  private pcm = new ArrayBuffer(WINDOW * 2);
  private view = new DataView(this.pcm);
  private readonly ratio: number;

  constructor(rate: number) {
    if (!Number.isFinite(rate) || rate <= 0)
      throw new RangeError("Invalid capture rate");
    this.ratio = rate / INPUT_RATE;
    this.remaining = this.ratio;
  }

  push(value: number, publish: (pcm: ArrayBuffer) => void) {
    let available = 1;
    while (available > 1e-9) {
      const portion = Math.min(this.remaining, available);
      this.accumulated += value * portion;
      this.remaining -= portion;
      available -= portion;
      if (this.remaining > 1e-9) continue;

      const clamped = Math.max(-1, Math.min(1, this.accumulated / this.ratio));
      this.view.setInt16(
        this.cursor * 2,
        Math.round(clamped * (clamped < 0 ? 32768 : 32767)),
        true,
      );
      this.accumulated = 0;
      this.remaining = this.ratio;
      if (++this.cursor === WINDOW) {
        publish(this.pcm);
        this.cursor = 0;
        this.pcm = new ArrayBuffer(WINDOW * 2);
        this.view = new DataView(this.pcm);
      }
    }
  }
}

export function sameTag(a: AudioTag | null, b: AudioTag) {
  return (
    a?.generation === b.generation &&
    a.turn === b.turn &&
    a.utterance === b.utterance
  );
}

export type CaptureMessage = {
  run: number;
  sequence: number;
  pcm: ArrayBuffer;
};

export class CaptureCredits {
  pending = 0;

  reserve() {
    if (this.pending >= WORKLET_CREDITS) return false;
    this.pending += 1;
    return true;
  }

  acknowledge() {
    this.pending = Math.max(0, this.pending - 1);
  }
}

export class Playback {
  private active: AudioTag | null = null;
  private sequence = 0;
  private noMore = false;
  private next = 0;
  private nodes = new Set<AudioBufferSourceNode>();

  constructor(
    private context: AudioContext,
    private complete: (tag: AudioTag) => void,
    private fail: (tag: AudioTag, reason: string) => void,
    private started: (tag: AudioTag, leadMs: number) => void,
    private dropped: (tag: AudioTag) => void,
  ) {}

  begin(tag: AudioTag) {
    this.stop();
    this.active = tag;
    this.sequence = 0;
    this.noMore = false;
  }

  push(chunk: Chunk) {
    if (!sameTag(this.active, chunk)) {
      this.dropped(chunk);
      return;
    }
    if (chunk.sequence < this.sequence) return;
    if (
      this.noMore ||
      chunk.sequence !== this.sequence ||
      this.nodes.size >= MAX_PLAYBACK_NODES ||
      this.next - this.context.currentTime + chunk.samples.length / chunk.rate >
        MAX_PLAYBACK_SECONDS
    ) {
      this.reject(
        chunk,
        "Speech playback missed audio or filled its queue. Repeat the instruction.",
      );
      return;
    }
    if (this.context.state !== "running") {
      this.reject(
        chunk,
        "Playback is blocked. Select Resume audio, then repeat the step.",
      );
      return;
    }
    const buffer = this.context.createBuffer(
      1,
      chunk.samples.length,
      chunk.rate,
    );
    const values = buffer.getChannelData(0);
    for (let index = 0; index < values.length; index++)
      values[index] = chunk.samples[index] / 32768;
    const node = this.context.createBufferSource();
    node.buffer = buffer;
    node.connect(this.context.destination);
    const start = Math.max(this.next, this.context.currentTime + 0.025);
    node.onended = () => {
      node.disconnect();
      this.nodes.delete(node);
      this.checkComplete();
    };
    this.nodes.add(node);
    node.start(start);
    this.next = start + buffer.duration;
    if (this.sequence++ === 0)
      this.started(chunk, (start - this.context.currentTime) * 1000);
  }

  end(tag: AudioTag, count: number) {
    if (!sameTag(this.active, tag)) return;
    if (count !== this.sequence) {
      this.reject(tag, "Speech playback missed audio. Repeat the instruction.");
      return;
    }
    this.noMore = true;
    this.checkComplete();
  }

  private checkComplete() {
    if (this.noMore && !this.nodes.size && this.active) {
      const tag = this.active;
      this.stop();
      this.complete(tag);
    }
  }

  private reject(tag: AudioTag, reason: string) {
    this.stop();
    this.fail(tag, reason);
  }

  stopIf(tag: AudioTag) {
    if (sameTag(this.active, tag)) this.stop();
  }

  stop() {
    this.active = null;
    for (const node of this.nodes) {
      node.onended = null;
      try {
        node.stop();
      } catch {
        // A node may already have finished between scheduling and cancellation.
      }
      node.disconnect();
    }
    this.nodes.clear();
    this.next = 0;
  }
}
