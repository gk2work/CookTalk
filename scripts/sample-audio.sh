#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
dest=.cheftalk/samples
mkdir -p "$dest"
sample() {
  local id="$1" phrase="$2"
  say -v "${3:-Samantha}" -o "$dest/$id.aiff" "$phrase"
  ffmpeg -hide_banner -loglevel error -y -i "$dest/$id.aiff" -ac 1 -ar 16000 "$dest/$id.wav"
}
sample start 'Start the pancake recipe.'
sample jump 'Wait, skip to step two.'
sample butter 'What can I use instead of butter?' Daniel
sample butter-samantha 'What can I use instead of butter?'
sample repeat 'Forget that, repeat step two.'
sample where 'Where were we?'
sample flour 'How much flour did you say?'
sample milk 'And the milk?'
sample oatmeal 'Switch to cinnamon oatmeal.'
sample ambiguous 'Can we go to step two or step three?'
sample next 'What do I do next?'
