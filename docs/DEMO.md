# Three-minute interview demo

Run `CHEFTALK_DEMO=1 scripts/run.sh` after the setup in the [README](../README.md). Open **http://127.0.0.1:8000** in Chrome. Check the microphone and volume in the room before starting. Allow the models to finish loading and open **Developer tools** so the event trace is easy to find.

| Time | Say and show |
| --- | --- |
| 0:00–0:25 | Select **Start session** and grant permission. Say “Start the pancake recipe.” Point to the transcript and the first step while ChefTalk speaks. |
| 0:25–0:55 | While the first instruction is audible, say “Wait, skip to step two.” Show the interrupted transcript, the new highlighted step, and `turn_invalidated` followed by `playback_stop_called` and `stop_ack`. |
| 0:55–1:30 | Say “What can I use instead of butter?” Wait until the panel shows **Looking up a substitute**, then immediately say “Forget that, repeat step two.” Look for `stale_tool_suppressed` after the original five seconds have elapsed. The checkpoint stays on step two. If the transcript mishears “butter,” ask again using clear pronunciation. |
| 1:30–2:00 | After the repeated instruction, enable **Remember recipe progress** and click **Drop WebSocket once**. Show the restored step and say “Where were we?” Explain that you disconnected the application transport on one Mac. |
| 2:00–2:30 | Click **Clear memory**. Show the empty recipe panel and remembering turned off. Ask “What step am I on?” ChefTalk asks you to start a recipe. |
| 2:30–3:00 | Start pancakes again and ask “Can we go to step two or step three?” Show the clarification and the unchanged step. Explain that the small local models sometimes mishear words or produce an ambiguous intent and the tool validator asks for a clearer request. |

Keep the distinction between a recipe commit and audio delivery concrete. If the disconnect happens after step two committed but before audio finishes, reconnect shows step two. Repeat reads the checkpoint. The old substitution can finish after cancellation, yet its answer cannot enter that newer turn.

The developer timings show when the browser schedules its first buffer and calls stop. They cannot establish when a loudspeaker actually starts or stops. For a Wi-Fi experiment, pair a second device via trusted HTTPS using the [LAN setup](../README.md#optional-paired-lan-setup), keep the backend on the Mac, and interrupt Wi-Fi on the client.
