import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createRoot } from "react-dom/client";
import {
  AudioLines,
  BookOpen,
  ChefHat,
  ChevronDown,
  CircleHelp,
  CookingPot,
  HardDrive,
  Mic,
  MicOff,
  Pause,
  Play,
  RotateCcw,
  Square,
  Terminal,
  Trash2,
  Volume2,
  WifiOff,
} from "lucide-react";
import { Client, type View } from "./client";
import type { Trace } from "./protocol";
import "./style.css";

const wave = [
  10, 18, 29, 17, 36, 54, 39, 23, 43, 63, 47, 28, 45, 60, 40, 24, 33, 19, 12,
];

function status(view: View) {
  switch (view.connection) {
    case "idle":
      return "Mic off";
    case "permission":
      return "Waiting for microphone permission";
    case "connecting":
      return "Connecting to the local backend";
    case "reconnecting":
      return "Reconnecting";
    case "retry":
      return "Connection lost";
    case "online":
      if (view.muted) return "Mic muted";
      if (view.audioBlocked) return "Audio suspended";
      return {
        listening: "Listening",
        hearing: "Hearing you",
        transcribing: "Transcribing",
        thinking: "Working on your request",
        "looking up": "Looking up a substitute",
        speaking: "Speaking · mic still on",
      }[view.stage];
  }
}

function voicePrompt(view: View) {
  if (view.connection === "idle") {
    return [
      "Ready when you are.",
      "Start once, then tell me what you’d like to cook.",
    ];
  }
  if (view.connection !== "online") {
    return [
      view.connection === "permission"
        ? "Let’s turn on your mic."
        : status(view),
      "",
    ];
  }
  if (view.muted)
    return ["Your mic is muted.", "Unmute whenever you’re ready."];
  if (view.audioBlocked)
    return ["Sound is paused.", "Resume audio to hear my replies."];
  switch (view.stage) {
    case "listening":
    case "hearing":
      return [
        "I’m listening.",
        view.recipe?.recipe
          ? "Ask me about this step, or tell me when you’re ready to move on."
          : "Tell me what you’d like to make.",
      ];
    case "transcribing":
    case "thinking":
      return ["One moment…", ""];
    case "looking up":
      return ["Let me check that.", "You can jump in if you change your mind."];
    case "speaking":
      return [
        "You can jump in.",
        "Ask a question or tell me to pause at any time.",
      ];
  }
}

function formatTrace(record: Trace) {
  return Object.entries(record)
    .filter(
      ([key]) =>
        ![
          "event",
          "browser_ms",
          "server_ms",
          "generation",
          "utterance",
          "turn",
        ].includes(key),
    )
    .map(([key, value]) => `${key}=${value}`)
    .join(" · ");
}

function DiagnosticPanel({ view, client }: { view: View; client: Client }) {
  const latest = (key: string) =>
    [...view.trace]
      .reverse()
      .find((record) => typeof record[key] === "number")?.[key];
  const display = (key: string) =>
    latest(key) === undefined ? "—" : `${latest(key)} ms`;
  return (
    <details className="diagnostics">
      <summary>
        <Terminal size={17} /> Developer tools{" "}
        <ChevronDown className="chevron" size={17} />
      </summary>
      <div className="diagnostic-content">
        <div className="metrics">
          <div>
            <span>Voice end to scheduled audio</span>
            <strong>{display("voice_end_to_scheduled_ms")}</strong>
          </div>
          <div>
            <span>Browser stop handler</span>
            <strong>{display("handler_ms")}</strong>
          </div>
          <div>
            <span>Connect to state snapshot</span>
            <strong>{display("connect_to_snapshot_ms")}</strong>
          </div>
          <div>
            <span>Late tool results suppressed</span>
            <strong>{view.suppressed}</strong>
          </div>
          <div>
            <span>Stale chunks rejected</span>
            <strong>{view.staleAudio}</strong>
          </div>
        </div>
        <p>
          Audio timings are browser estimates. Browser and server clocks are
          shown separately.
        </p>
        {view.demo && (
          <button
            className="secondary"
            disabled={view.connection !== "online"}
            onClick={client.dropConnection}
          >
            <WifiOff size={16} /> Drop WebSocket once
          </button>
        )}
        <div className="trace" aria-label="Developer event trace" tabIndex={0}>
          {view.trace.length ? (
            [...view.trace].reverse().map((record, index) => (
              <div key={`${record.server_ms ?? record.browser_ms}-${index}`}>
                <span>
                  {record.server_ms === undefined ? "browser" : "server"}{" "}
                  {record.server_ms ?? record.browser_ms} ms
                </span>
                <code>{record.event}</code>
                <span>
                  {record.generation ? `g${record.generation}` : ""}{" "}
                  {record.turn ? ` t${record.turn}` : ""} {formatTrace(record)}
                </span>
              </div>
            ))
          ) : (
            <p>Events will appear after you start a session.</p>
          )}
        </div>
      </div>
    </details>
  );
}

function Conversation({ client, view }: { client: Client; view: View }) {
  const transcript = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (transcript.current)
      transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [view.transcript]);
  const idle = view.connection === "idle";
  const online = view.connection === "online";
  const animated =
    online && !view.muted && ["hearing", "speaking"].includes(view.stage);
  const [prompt, hint] = voicePrompt(view);
  return (
    <section
      className="card conversation"
      aria-labelledby="conversation-heading"
    >
      <header className="card-head">
        <div className="section-label">
          <AudioLines size={17} />
          <h2 id="conversation-heading">Cook with ChefTalk</h2>
        </div>
        <span
          className={`session-status ${online && !view.muted ? "status-live" : ""}`}
          role="status"
        >
          <span className="dot" />
          {status(view)}
        </span>
      </header>
      <div className="voice">
        <div
          className={`wave-shell ${animated ? "animated" : ""}`}
          aria-hidden="true"
        >
          <div className="wave">
            {wave.map((height, index) => (
              <i
                key={index}
                style={{ height, animationDelay: `${index * -57}ms` }}
              />
            ))}
          </div>
        </div>
        <h3>{prompt}</h3>
        <p className="voice-hint">{hint}</p>
        <div className="controls">
          {idle ? (
            <button className="primary" onClick={() => void client.start()}>
              <Mic size={18} /> Start session
            </button>
          ) : (
            <>
              {view.connection === "retry" && (
                <button className="primary" onClick={client.retry}>
                  <RotateCcw size={17} /> Retry
                </button>
              )}
              {view.audioBlocked && (
                <button className="primary" onClick={client.resumeAudio}>
                  <Volume2 size={17} /> Resume audio
                </button>
              )}
              <button
                className="secondary"
                aria-pressed={view.muted}
                onClick={client.toggleMute}
                disabled={view.connection === "permission"}
              >
                {view.muted ? <Mic size={17} /> : <MicOff size={17} />}
                {view.muted ? "Unmute mic" : "Mute mic"}
              </button>
              <button className="secondary end" onClick={client.end}>
                <Square size={14} /> End session
              </button>
            </>
          )}
        </div>
        {view.mode === "fake" && (
          <p className="warning">
            Rule-based test mode · microphone transcription unavailable
          </p>
        )}
      </div>
      {view.notice && (
        <div className="notice" role="status">
          {view.notice}
        </div>
      )}
      <div className="transcript">
        <div className="section-label">
          <h2>Conversation</h2>
        </div>
        <div
          ref={transcript}
          className="messages"
          aria-label="Recent conversation"
          role="log"
        >
          {view.transcript.length === 0 ? (
            <div className="empty-transcript">
              <p>“Let’s make pancakes.”</p>
              <span>Or ask “What can I cook?”</span>
            </div>
          ) : (
            view.transcript.map((line, index) => (
              <article
                className={`message ${line.role}`}
                data-turn={line.turn}
                key={`${line.generation}-${line.turn}-${index}`}
              >
                <div className="message-label">
                  {line.role === "user" ? "You" : "ChefTalk"}
                  {line.delivery === "interrupted" && <span>Interrupted</span>}
                </div>
                <p>{line.text}</p>
              </article>
            ))
          )}
        </div>
      </div>
    </section>
  );
}

function RecipePanel({ client, view }: { client: Client; view: View }) {
  const recipe = view.recipe?.recipe;
  const step = view.recipe?.step ?? 1;
  const ready = view.connection === "online";
  return (
    <aside className="sidebar">
      <section className="card recipe" aria-labelledby="recipe-heading">
        <header className="card-head">
          <div className="section-label">
            <BookOpen size={17} />
            <h2 id="recipe-heading">Recipe progress</h2>
          </div>
          {recipe && (
            <span className="step-count">
              {view.recipe?.paused
                ? "Paused"
                : `${step} of ${recipe.steps.length}`}
            </span>
          )}
        </header>
        {recipe ? (
          <div className="recipe-body">
            <h3>{recipe.name}</h3>
            <ol className="steps">
              {recipe.steps.map((item, index) => (
                <li
                  key={item.id}
                  className={step === index + 1 ? "current" : ""}
                  aria-current={step === index + 1 ? "step" : undefined}
                >
                  <span className="step-number">{index + 1}</span>
                  <div>
                    <strong>{item.title}</strong>
                    {step === index + 1 && <p>{item.text}</p>}
                  </div>
                </li>
              ))}
            </ol>
            <div className="recipe-actions">
              <button
                className="secondary"
                disabled={!ready}
                onClick={() => client.recipeCommand("repeat")}
              >
                <RotateCcw size={15} /> Repeat
              </button>
              <button
                className="secondary"
                disabled={!ready}
                onClick={() =>
                  client.recipeCommand(
                    view.recipe?.paused ? "resume_recipe" : "pause_recipe",
                  )
                }
              >
                {view.recipe?.paused ? <Play size={15} /> : <Pause size={15} />}
                {view.recipe?.paused ? "Resume" : "Pause"}
              </button>
            </div>
          </div>
        ) : (
          <div className="recipe-body">
            <span className="pot" aria-hidden="true">
              <CookingPot size={27} strokeWidth={1.5} />
            </span>
            <h3>What are we cooking?</h3>
            <p>Say “Start” followed by a recipe name.</p>
            <ul className="recipe-list">
              {view.recipes.map((name) => (
                <li key={name}>
                  <span className="list-dot" />
                  {name}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
      <section className="card memory" aria-labelledby="memory-heading">
        <header className="card-head">
          <div className="section-label">
            <HardDrive size={17} />
            <h2 id="memory-heading">Local memory</h2>
          </div>
        </header>
        <div className="memory-body">
          <label className="memory-setting">
            <span>Remember recipe progress</span>
            <input
              type="checkbox"
              role="switch"
              checked={view.remembered}
              disabled={!ready || view.memoryPending}
              onChange={(event) => client.remember(event.target.checked)}
            />
            <span className="switch" aria-hidden="true" />
          </label>
          <p>
            Saves your recipe, step and pause state on this computer. Audio and
            conversation history stay out of storage.
          </p>
          <button
            className="clear"
            disabled={(!ready && !client.hasCredential()) || view.memoryPending}
            onClick={() => void client.clear()}
          >
            <Trash2 size={15} /> Clear memory
          </button>
        </div>
      </section>
      <details className="tips">
        <summary>
          <CircleHelp size={16} /> What can I say?{" "}
          <ChevronDown className="chevron" size={16} />
        </summary>
        <ul>
          <li>“What do I do next?”</li>
          <li>“Wait, skip to step two.”</li>
          <li>“What can I use instead of butter?”</li>
          <li>“Where were we?”</li>
        </ul>
      </details>
    </aside>
  );
}

function App() {
  const client = useMemo(() => new Client(), []);
  const view = useSyncExternalStore(client.subscribe, client.snapshot);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    fetch("/api/health", { signal: abort.signal })
      .then((result) => setReady(result.ok))
      .catch(() => {});
    const stop = () => client.dispose();
    window.addEventListener("pagehide", stop);
    return () => {
      abort.abort();
      window.removeEventListener("pagehide", stop);
      stop();
    };
  }, [client]);

  return (
    <>
      <header className="topbar">
        <div className="top-inner">
          <div className="brand">
            <span className="brand-mark">
              <ChefHat size={23} strokeWidth={1.8} />
            </span>{" "}
            ChefTalk
          </div>
          <span className="local-status">
            <span className="dot" />
            {view.mode === "fake"
              ? "Test mode"
              : view.connection === "online" || ready
                ? "Local backend"
                : "Local voice assistant"}
          </span>
        </div>
      </header>
      <main className="layout">
        <header className="intro">
          <h1>Cook hands-free.</h1>
          <p>Talk through a recipe, one step at a time.</p>
        </header>
        <div className="grid">
          <Conversation client={client} view={view} />
          <RecipePanel client={client} view={view} />
        </div>
        <DiagnosticPanel client={client} view={view} />
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
