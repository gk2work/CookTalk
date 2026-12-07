import { CaptureCredits, Resampler } from "./audio";

declare const sampleRate: number;
declare const AudioWorkletProcessor: new () => { port: MessagePort };
declare function registerProcessor(
  name: string,
  type: typeof AudioWorkletProcessor,
): void;

class CaptureProcessor extends AudioWorkletProcessor {
  private resampler = new Resampler(sampleRate);
  private credits = new CaptureCredits();
  private run = 0;
  private sequence = 0;
  private enabled = false;
  private publish = (pcm: ArrayBuffer) => {
    const sequence = this.sequence++ >>> 0;
    if (this.credits.reserve())
      this.port.postMessage({ run: this.run, sequence, pcm }, [pcm]);
  };

  constructor() {
    super();
    this.port.onmessage = ({ data }) => {
      if (data.type === "ack") {
        this.credits.acknowledge();
      } else if (data.type === "configure") {
        this.enabled = data.enabled;
        this.run = data.run;
        this.sequence = 0;
        this.resampler = new Resampler(sampleRate);
      }
    };
  }

  process(inputs: Float32Array[][]) {
    const channels = inputs[0];
    if (!this.enabled || !channels?.length) return true;
    for (let index = 0; index < channels[0].length; index++) {
      let value = 0;
      for (const channel of channels) value += channel[index];
      this.resampler.push(value / channels.length, this.publish);
    }
    return true;
  }
}

registerProcessor("cheftalk-capture", CaptureProcessor);
