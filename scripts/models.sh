#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
models="${CHEFTALK_MODELS:-models}"
mkdir -p "$models"

verify() {
  local expected="$1" target="$2" digest
  digest="$(shasum -a 256 "$target")"
  if [[ "${digest%% *}" != "$expected" ]]; then
    printf 'Checksum mismatch for %s. Move it aside and run scripts/models.sh again.\n' "$target" >&2
    return 1
  fi
}

download() {
  local name="$1" expected="$2" url="$3" target="$models/$1" temp
  if [[ -s "$target" ]]; then
    verify "$expected" "$target"
    return
  fi
  temp="$(mktemp "$target.XXXXXX")"
  if curl --fail --location --retry 3 --silent --show-error "$url" -o "$temp" &&
     verify "$expected" "$temp"; then
    mv "$temp" "$target"
    printf 'Downloaded and verified %s\n' "$name"
  else
    rm -f "$temp"
    return 1
  fi
}

whisper_rev=5359861c739e955e79d9a303bcbc70fb988958b1
whisper_model="${CHEFTALK_WHISPER_MODEL:-ggml-base.en.bin}"
case "$whisper_model" in
  ggml-base.en.bin) whisper_sha=a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002 ;;
  ggml-tiny.en.bin) whisper_sha=921e4cf8686fdd993dcd081a5da5b6c365bfde1162e72b08d75ac75289920b1f ;;
  ggml-tiny.en-q5_1.bin) whisper_sha=c77c5766f1cef09b6b7d47f21b546cbddd4157886b3b5d6d4f709e91e66c7c2b ;;
  *) echo "Use a supported ggml Whisper filename or supply the configured model locally." >&2; exit 1 ;;
esac
download "$whisper_model" "$whisper_sha" "https://huggingface.co/ggerganov/whisper.cpp/resolve/$whisper_rev/$whisper_model?download=true" &
workers=("$!")
download silero_vad.onnx 1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3 https://raw.githubusercontent.com/snakers4/silero-vad/v6.2/src/silero_vad/data/silero_vad.onnx &
workers+=("$!")
kokoro=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
download kokoro-v1.0.int8.onnx 6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb "$kokoro/kokoro-v1.0.int8.onnx" &
workers+=("$!")
download voices-v1.0.bin bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d "$kokoro/voices-v1.0.bin" &
workers+=("$!")
download qwen2.5-1.5b-instruct-q4_k_m.gguf 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e 'https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf?download=true' &
workers+=("$!")
status=0
for worker in "${workers[@]}"; do wait "$worker" || status=1; done
if [[ "$status" == 0 ]]; then printf 'Verified local models in %s\n' "$models"; fi
exit "$status"
