import workletUrl from "./capture.worklet?worker&url";
import {
  capturePacket,
  parseChunk,
  Playback,
  sameTag,
  SOCKET_HIGH_WATER,
  type AudioTag,
  type CaptureMessage,
} from "./audio";
import {
  parseMessage,
  type Command,
  type Message,
  type Mode,
  type RecipeState,
  type Stage,
  type Trace,
  type Transcript,
} from "./protocol";

type Connection =
  | "idle"
  | "permission"
  | "connecting"
  | "online"
  | "reconnecting"
  | "retry";
export type View = {
  connection: Connection;
  stage: Stage;
  muted: boolean;
  remembered: boolean;
  memoryPending: boolean;
  audioBlocked: boolean;
  recipe: RecipeState | null;
  transcript: Transcript[];
  trace: Trace[];
  notice: string;
  mode: Mode | null;
  demo: boolean;
  suppressed: number;
  staleAudio: number;
  recipes: string[];
};

const STORAGE_KEY = "cheftalk.resume.v1";
const INITIAL: View = {
  connection: "idle",
  stage: "listening",
  muted: false,
  remembered: false,
  memoryPending: false,
  audioBlocked: false,
  recipe: null,
  transcript: [],
  trace: [],
  notice: "",
  mode: null,
  demo: false,
  suppressed: 0,
  staleAudio: 0,
  recipes: ["Eggless pancakes", "Cinnamon oatmeal"],
};

function storage(
  kind: "localStorage" | "sessionStorage",
  operation: "get" | "delete" | "set",
  value?: string,
) {
  try {
    const store = window[kind];
    if (operation === "get") return store.getItem(STORAGE_KEY);
    if (operation === "set" && value) store.setItem(STORAGE_KEY, value);
    else store.removeItem(STORAGE_KEY);
  } catch {
    // Private contexts can block storage. A running tab can still reconnect in memory.
  }
  return null;
}

function micError(error: unknown) {
  if (!(error instanceof DOMException))
    return "Audio couldn't start. Reload the page and try again.";
  switch (error.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Microphone access was denied or dismissed. Allow it in this site's permissions and try again.";
    case "NotFoundError":
      return "No microphone was found. Connect an input device and try again.";
    case "NotReadableError":
    case "AbortError":
      return "The microphone couldn't open. Reconnect it or close other apps using it, then try again.";
    default:
      return "Audio couldn't start. Reload the page and check your microphone settings.";
  }
}

export class Client {
  private view: View = INITIAL;
  private listeners = new Set<() => void>();
  private running = false;
  private lifecycle = 0;
  private socket: WebSocket | null = null;
  private generation = 0;
  private lastTurn = 0;
  private activeTurn: AudioTag | null = null;
  private credential =
    storage("sessionStorage", "get") ?? storage("localStorage", "get");
  private operation: string | null = null;
  private attempts = 0;
  private retryTimer = 0;
  private handshakeTimer = 0;
  private openingAt = 0;
  private context: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private worklet: AudioWorkletNode | null = null;
  private sink: GainNode | null = null;
  private playback: Playback | null = null;
  private captureRun = 0;
  private captureGap = false;
  private sentFrames = new Map<number, number>();
  private voiceEnd: number | null = null;
  private browserMetrics = new Map<string, number>();

  subscribe = (callback: () => void) => {
    this.listeners.add(callback);
    return () => {
      this.listeners.delete(callback);
    };
  };

  snapshot = () => this.view;

  private update(patch: Partial<View>) {
    this.view = { ...this.view, ...patch };
    for (const listener of this.listeners) listener();
  }

  private trace(record: Trace) {
    this.update({ trace: [...this.view.trace.slice(-119), record] });
  }

  private metric(record: Trace) {
    this.trace({ ...record, browser_ms: Math.round(performance.now()) });
  }

  async start() {
    if (this.running) return;
    if (
      !window.isSecureContext ||
      !navigator.mediaDevices?.getUserMedia ||
      !window.AudioContext ||
      !window.AudioWorkletNode
    ) {
      this.update({
        notice:
          "Open ChefTalk on localhost or trusted HTTPS in a browser with AudioWorklet support.",
      });
      return;
    }
    this.running = true;
    const lifetime = ++this.lifecycle;
    this.update({
      connection: "permission",
      notice: "",
      muted: false,
      stage: "listening",
    });
    try {
      const context = (this.context = new AudioContext({
        latencyHint: "interactive",
      }));
      // Resume in the Start gesture while the browser is deciding microphone permissions.
      const resumed = context.resume().catch(() => {});
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: false,
          channelCount: 1,
        },
      });
      if (lifetime !== this.lifecycle) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      this.stream = stream;
      const track = stream.getAudioTracks()[0];
      if (!track) throw new DOMException("No input track", "NotFoundError");
      track.onended = () => {
        this.end();
        this.update({
          notice:
            "The microphone was disconnected or permission was revoked. Reconnect or allow it, then Start again.",
        });
      };
      track.onmute = () =>
        this.update({
          notice:
            "The browser temporarily stopped delivering microphone audio.",
        });
      track.onunmute = () => {
        if (this.view.notice.startsWith("The browser temporarily"))
          this.update({ notice: "" });
      };
      await context.audioWorklet.addModule(workletUrl);
      if (lifetime !== this.lifecycle) return;
      void resumed;
      this.source = context.createMediaStreamSource(stream);
      this.worklet = new AudioWorkletNode(context, "cheftalk-capture");
      this.sink = context.createGain();
      this.sink.gain.value = 0;
      this.source
        .connect(this.worklet)
        .connect(this.sink)
        .connect(context.destination);
      this.worklet.port.onmessage = ({ data }: MessageEvent<CaptureMessage>) =>
        this.capture(data);
      this.worklet.onprocessorerror = () => {
        this.end();
        this.update({
          notice:
            "The capture processor stopped. Select Start to reopen the microphone.",
        });
      };
      this.playback = new Playback(
        context,
        (tag) => {
          this.delivered(tag, "spoken");
          this.send("played", tagIds(tag));
        },
        (tag, reason) => {
          this.delivered(tag, "interrupted");
          this.send("playback_failed", tagIds(tag));
          this.update({ notice: reason });
          if (context.state !== "running") this.update({ audioBlocked: true });
        },
        (tag, lead) => this.firstAudio(tag, lead),
        (tag) => this.dropAudio(tag),
      );
      context.onstatechange = () => {
        if (this.context === context)
          this.update({ audioBlocked: context.state !== "running" });
      };
      this.update({ audioBlocked: context.state !== "running" });
      const settings = track.getSettings();
      this.metric({
        event: "microphone_open",
        capture_clock_hz: context.sampleRate,
        track_hz: settings.sampleRate,
        channels: settings.channelCount,
        echo_cancellation: settings.echoCancellation,
        auto_gain: settings.autoGainControl,
        noise_suppression: settings.noiseSuppression,
      });
      this.attempts = 0;
      this.connect();
    } catch (error) {
      if (lifetime !== this.lifecycle) return;
      this.end();
      this.update({ notice: micError(error) });
    }
  }

  end = () => this.shutdown(true);

  dispose = () => this.shutdown(false);

  private shutdown(explicit: boolean) {
    if (!this.running) return;
    this.running = false;
    this.lifecycle++;
    window.clearTimeout(this.retryTimer);
    window.clearTimeout(this.handshakeTimer);
    if (explicit) this.send("end");
    const socket = this.socket;
    this.socket = null;
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close(1000);
    this.generation = 0;
    this.operation = null;
    this.stopCurrent();
    if (this.worklet) {
      this.worklet.port.onmessage = null;
      this.worklet.port.close();
      this.worklet.disconnect();
    }
    this.sink?.disconnect();
    this.source?.disconnect();
    this.stream?.getTracks().forEach((track) => {
      track.onended = track.onmute = track.onunmute = null;
      track.stop();
    });
    const context = this.context;
    this.context = null;
    if (context) {
      context.onstatechange = null;
      void context.close().catch(() => {});
    }
    this.stream = this.source = this.worklet = this.sink = this.playback = null;
    this.sentFrames.clear();
    if (explicit && !this.view.remembered) this.storeCredential(null, false);
    this.update({
      connection: "idle",
      muted: false,
      audioBlocked: false,
      memoryPending: false,
      stage: "listening",
      notice: "",
      transcript: [],
      recipe: this.view.remembered ? this.view.recipe : null,
    });
  }

  private storeCredential(token: string | null, remembered: boolean) {
    this.credential = token;
    storage("sessionStorage", token ? "set" : "delete", token ?? undefined);
    storage(
      "localStorage",
      token && remembered ? "set" : "delete",
      token ?? undefined,
    );
  }

  private connect() {
    if (!this.running || this.socket) return;
    const url = new URL("/api/voice", window.location.href);
    url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const socket = (this.socket = new WebSocket(url));
    this.openingAt = performance.now();
    this.update({ connection: this.attempts ? "reconnecting" : "connecting" });
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      if (socket !== this.socket) return;
      socket.send(
        JSON.stringify({ v: 1, type: "hello", credential: this.credential }),
      );
    };
    socket.onmessage = ({ data }) => {
      if (socket !== this.socket) return;
      if (data instanceof ArrayBuffer) {
        const chunk = parseChunk(data);
        if (chunk && chunk.generation === this.generation)
          this.playback?.push(chunk);
        else if (chunk) this.dropAudio(chunk);
        return;
      }
      const message = typeof data === "string" ? parseMessage(data) : null;
      if (message) this.message(message);
    };
    socket.onclose = ({ code }) => {
      if (socket !== this.socket) return;
      this.socket = null;
      window.clearTimeout(this.handshakeTimer);
      this.generation = 0;
      this.configureCapture();
      this.stopCurrent();
      this.update({ memoryPending: false, stage: "listening" });
      if (code === 4001) {
        // Another tab owns this connection. Close this tab's mic without sending End.
        this.end();
        this.credential = null;
        storage("sessionStorage", "delete");
        this.update({
          remembered: false,
          recipe: null,
          notice:
            "This session moved to another tab. Start here to open a new session.",
        });
      } else {
        this.scheduleReconnect(code === 4003);
      }
    };
    this.handshakeTimer = window.setTimeout(() => {
      if (socket === this.socket) socket.close(4000, "Handshake timed out");
    }, 5500);
  }

  private scheduleReconnect(fresh: boolean) {
    if (!this.running) return;
    this.attempts = fresh ? 1 : this.attempts + 1;
    if (this.attempts > 6) {
      this.update({
        connection: "retry",
        notice:
          "Can't reach the local backend. Check that ChefTalk is running, then select Retry.",
      });
      return;
    }
    this.update({ connection: "reconnecting" });
    const base = Math.min(5000, 350 * 2 ** (this.attempts - 1));
    this.retryTimer = window.setTimeout(
      () => this.connect(),
      base * (0.8 + Math.random() * 0.4),
    );
  }

  retry = () => {
    if (!this.running || this.socket) return;
    window.clearTimeout(this.retryTimer);
    this.attempts = 0;
    this.update({ notice: "" });
    this.connect();
  };

  private message(message: Message) {
    if (message.type === "resume_failed") {
      this.storeCredential(null, false);
      this.operation = null;
      this.update({ notice: message.message, recipe: null, remembered: false });
      return;
    }
    if (message.type === "notice" && !message.generation) {
      this.update({ notice: message.message });
      return;
    }
    if (message.type === "ready") {
      window.clearTimeout(this.handshakeTimer);
      this.generation = message.generation;
      this.lastTurn = 0;
      this.attempts = 0;
      this.storeCredential(message.credential, message.remembered);
      this.update({
        connection: "online",
        recipe: message.state,
        demo: message.demo,
        mode: message.mode,
        remembered: message.remembered,
        suppressed: message.suppressed,
        recipes: message.recipes,
        ...(message.recovery !== "new"
          ? {
              notice: message.state.recipe
                ? "Reconnected. Recipe progress restored."
                : "Reconnected. No recipe was active.",
            }
          : {}),
      });
      this.metric({
        event: "snapshot_received",
        generation: message.generation,
        recovery: message.recovery,
        connect_to_snapshot_ms: Math.round(performance.now() - this.openingAt),
      });
      this.send("mute", { enabled: this.view.muted });
      if (this.operation && message.recovery !== "new")
        this.send("retry", { operation: this.operation });
      this.configureCapture();
      return;
    }
    if (message.generation !== this.generation) return;
    switch (message.type) {
      case "turn":
        if (message.turn <= this.lastTurn) return;
        this.lastTurn = message.turn;
        this.stopCurrent();
        this.activeTurn = message;
        this.operation = message.operation;
        this.voiceEnd = null;
        this.playback?.begin(message);
        this.update({ stage: message.status, notice: "" });
        break;
      case "transcript":
        if (!sameTag(this.activeTurn, message)) return;
        this.update({
          transcript: [
            ...this.view.transcript.slice(-23),
            {
              ...message,
              delivery: message.role === "user" ? "spoken" : "pending",
            },
          ],
        });
        break;
      case "audio_end":
        this.playback?.end(message, message.chunks);
        break;
      case "stop": {
        const receipt = performance.now();
        this.playback?.stopIf(message);
        if (sameTag(this.activeTurn, message)) this.activeTurn = null;
        this.delivered(message, "interrupted");
        this.metric({
          event: "playback_stop_called",
          turn: message.turn,
          utterance: message.utterance,
          generation: this.generation,
          handler_ms: +(performance.now() - receipt).toFixed(3),
          reason: message.reason,
        });
        this.send("stopped", {
          turn: message.turn,
          utterance: message.utterance,
        });
        break;
      }
      case "state":
        this.storeCredential(this.credential, message.remembered);
        this.update({
          recipe: message.state,
          remembered: message.remembered,
          memoryPending: false,
        });
        break;
      case "status":
        this.update({ stage: message.status });
        break;
      case "notice":
        this.update({ notice: message.message, memoryPending: false });
        break;
      case "trace":
        this.trace(message.record);
        if (
          message.record.event === "vad_endpoint" &&
          message.record.turn === this.activeTurn?.turn &&
          typeof message.record.last_voice_sequence === "number"
        ) {
          this.voiceEnd =
            this.sentFrames.get(message.record.last_voice_sequence) ?? null;
        }
        if (message.record.event === "stale_tool_suppressed") {
          this.update({ suppressed: Number(message.record.suppressed) });
        }
        if (message.record.event === "memory_cleared") {
          this.operation = null;
          this.update({ transcript: [] });
        }
        break;
      case "retry_result":
        this.operation = null;
        break;
    }
  }

  private stopCurrent() {
    this.playback?.stop();
    if (this.activeTurn) this.delivered(this.activeTurn, "interrupted");
    this.activeTurn = null;
  }

  private delivered(tag: AudioTag, delivery: "spoken" | "interrupted") {
    this.update({
      transcript: this.view.transcript.map((line) =>
        sameTag(line, tag) &&
        line.role === "assistant" &&
        line.delivery === "pending"
          ? { ...line, delivery }
          : line,
      ),
    });
  }

  private firstAudio(tag: AudioTag, lead: number) {
    const base = (this.context?.baseLatency ?? 0) * 1000;
    this.metric({
      event: "first_audio_scheduled",
      ...tagIds(tag),
      lead_ms: Math.round(lead),
      ...(this.voiceEnd === null
        ? {}
        : {
            voice_end_to_scheduled_ms: Math.round(
              performance.now() + lead + base - this.voiceEnd,
            ),
          }),
    });
  }

  private dropAudio(tag: AudioTag) {
    const key = "last_stale_audio";
    if (performance.now() - (this.browserMetrics.get(key) ?? -1000) >= 250) {
      this.browserMetrics.set(key, performance.now());
      this.metric({ event: "stale_audio_rejected", ...tagIds(tag) });
    }
    this.update({ staleAudio: this.view.staleAudio + 1 });
  }

  private send(type: string, fields: Record<string, unknown> = {}) {
    if (!this.generation || this.socket?.readyState !== WebSocket.OPEN)
      return false;
    this.socket.send(
      JSON.stringify({ ...fields, v: 1, type, generation: this.generation }),
    );
    return true;
  }

  private configureCapture() {
    this.captureGap = false;
    this.sentFrames.clear();
    this.worklet?.port.postMessage({
      type: "configure",
      run: ++this.captureRun,
      enabled:
        this.view.connection === "online" &&
        Boolean(this.generation) &&
        !this.view.muted,
    });
  }

  private capture({ run, sequence, pcm }: CaptureMessage) {
    this.worklet?.port.postMessage({ type: "ack" });
    const socket = this.socket;
    if (
      run !== this.captureRun ||
      !this.generation ||
      this.view.muted ||
      socket?.readyState !== WebSocket.OPEN
    )
      return;
    if (socket.bufferedAmount >= SOCKET_HIGH_WATER) {
      if (!this.captureGap) this.metric({ event: "capture_backpressure" });
      this.captureGap = true;
      return;
    }
    if (this.captureGap) {
      this.send("gap");
      this.captureGap = false;
    }
    socket.send(capturePacket(this.generation, sequence, pcm));
    this.sentFrames.set(sequence, performance.now());
    if (this.sentFrames.size > 128)
      this.sentFrames.delete(this.sentFrames.keys().next().value!);
  }

  toggleMute = () => {
    const enabled = !this.view.muted;
    this.update({ muted: enabled });
    this.stream?.getAudioTracks().forEach((track) => {
      track.enabled = !enabled;
    });
    this.send("mute", { enabled });
    this.configureCapture();
  };

  resumeAudio = async () => {
    if (!this.context) return;
    await this.context.resume().catch(() => {});
    if (this.context?.state === "running")
      this.update({ audioBlocked: false, notice: "" });
  };

  remember = (enabled: boolean) => {
    if (this.send("remember", { enabled }))
      this.update({ memoryPending: true });
  };

  hasCredential = () => Boolean(this.credential);

  clear = async () => {
    if (this.send("clear")) {
      this.update({ memoryPending: true });
      return;
    }
    if (!this.credential || this.view.memoryPending) return;
    this.update({ memoryPending: true });
    try {
      const result = await fetch("/api/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credential: this.credential }),
      });
      if (!result.ok) throw new Error("Delete failed");
      this.storeCredential(null, false);
      this.update({
        remembered: false,
        recipe: null,
        transcript: [],
        notice: "Cleared recipe progress and turned off remembering.",
      });
    } catch {
      this.update({
        notice:
          "Couldn't clear saved progress. Check the local backend and try again.",
      });
    } finally {
      this.update({ memoryPending: false });
    }
  };

  recipeCommand = (command: Command) => {
    this.send("recipe_command", { command });
  };
  dropConnection = () => {
    if (this.view.demo) this.send("drop");
  };
}

function tagIds(tag: AudioTag) {
  return {
    generation: tag.generation,
    turn: tag.turn,
    utterance: tag.utterance,
  };
}
