#!/usr/bin/env bash
# Build everything the assistant needs that is not in git: step 2 of 3 on a
# clean install, after setup-system.sh and a reboot. Run without sudo.
#
#   bash scripts/install.sh              # every step
#   bash scripts/install.sh python llm   # only these steps
#
# Steps: python satellite models llm services. Safe to run again; finished
# downloads and builds are kept.
set -euo pipefail

if [[ $EUID -eq 0 ]]; then
  echo "Run without sudo." >&2
  exit 1
fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "${REPO}"
export PATH="${HOME}/.local/bin:${PATH}"

# The versions the assistant was tested with. Python packages are pinned in
# requirements/*.txt.
UV_VERSION=0.10.12
PYTHON_VERSION=3.12
LVA_REPO=https://github.com/OHF-Voice/linux-voice-assistant
LVA_COMMIT=600b7abd4af3b09ba902f5006c96bd1a1712204d
LLAMA_REPO=https://github.com/ggml-org/llama.cpp
LLAMA_COMMIT=aa75ff3239f9cc675b081697deda9e1b112345c6 # b12282
LLM_FILE=Qwen3.5-4B-Q4_K_M.gguf
LLM_URL="https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/resolve/8d43d974efc48399cb58957ad49c8b26bf5a109c/${LLM_FILE}"
LLM_SHA256=217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14
VOICE=en_US-lessac-medium
VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/${VOICE}.onnx"
VOICE_SHA256=5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f
STT_REPO=istupakov/parakeet-tdt-0.6b-v2-onnx

# checkout URL COMMIT DIR: clone if missing, then switch to the pinned commit.
checkout() {
  if [[ ! -e "$3" ]]; then
    git clone --quiet --filter=blob:none "$1" "$3"
  fi
  if [[ "$(git -C "$3" rev-parse HEAD)" != "$2" ]]; then
    git -C "$3" fetch --quiet origin "$2"
    git -C "$3" checkout --quiet --detach "$2"
  fi
}

# download URL SHA256 FILE: resumable, and only moved into place once verified.
download() {
  if [[ -f "$3" ]] && echo "$2  $3" | sha256sum --check --status; then
    echo "$3 is already here"
    return
  fi
  curl --fail --location --retry 5 --continue-at - --output "$3.part" "$1"
  if ! echo "$2  $3.part" | sha256sum --check --status; then
    rm -f "$3.part"
    echo "Checksum mismatch for $3; run this step again." >&2
    return 1
  fi
  mv "$3.part" "$3"
}

step_python() {
  if ! command -v uv >/dev/null; then
    curl --fail --silent --show-error --location "https://astral.sh/uv/${UV_VERSION}/install.sh" | sh
  fi
  local pair name venv
  for pair in services:.venv tts:.venv-tts satellite:.venv-satellite; do
    name="${pair%%:*}" venv="${pair##*:}"
    echo "--- ${venv}"
    if [[ "$("${venv}/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" != "${PYTHON_VERSION}" ]]; then
      uv venv --quiet --clear --python "${PYTHON_VERSION}" "${venv}"
    fi
    uv pip sync --quiet --python "${venv}/bin/python" "requirements/${name}.txt"
  done
}

step_satellite() {
  mkdir -p vendor state
  checkout "${LVA_REPO}" "${LVA_COMMIT}" vendor/linux-voice-assistant
}

step_models() {
  mkdir -p models/piper
  download "${LLM_URL}" "${LLM_SHA256}" "models/${LLM_FILE}"
  download "${VOICE_URL}" "${VOICE_SHA256}" "models/piper/${VOICE}.onnx"
  curl --fail --silent --show-error --location --retry 5 \
    --output "models/piper/${VOICE}.onnx.json" "${VOICE_URL}.json"
  # Speech-to-text model, kept in the Hugging Face cache where onnx-asr looks.
  .venv/bin/hf download "${STT_REPO}" config.json vocab.txt \
    encoder-model.int8.onnx decoder_joint-model.int8.onnx >/dev/null
}

step_llm() {
  local nvcc=/usr/local/cuda/bin/nvcc dir=vendor/llama.cpp
  if [[ ! -x "${nvcc}" ]]; then
    echo "${nvcc} is missing; run: sudo bash scripts/setup-system.sh" >&2
    return 1
  fi
  mkdir -p vendor
  checkout "${LLAMA_REPO}" "${LLAMA_COMMIT}" "${dir}"
  # 87 is the Orin GPU. Two jobs, because more can run out of memory.
  cmake -S "${dir}" -B "${dir}/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CUDA_COMPILER="${nvcc}" -DCMAKE_CUDA_ARCHITECTURES=87 -DGGML_CUDA=ON \
    -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_BUILD_APP=OFF
  cmake --build "${dir}/build" --target llama-server -j "${BUILD_JOBS:-2}"
  # Captured first: with pipefail, grep -q closing the pipe early would fail it.
  local devices
  devices="$("${dir}/build/bin/llama-server" --list-devices 2>&1)"
  if ! grep -q CUDA0 <<<"${devices}"; then
    echo "llama-server was built but does not see the GPU:" >&2
    echo "${devices}" >&2
    return 1
  fi
}

step_services() {
  if [[ "${REPO}" != "${HOME}/voice-assistant-jetson-pi" ]]; then
    echo "The service files expect this repository at ${HOME}/voice-assistant-jetson-pi" >&2
    return 1
  fi
  bash scripts/install-services.sh
}

steps=("$@")
if [[ ${#steps[@]} -eq 0 ]]; then
  steps=(python satellite models llm services)
fi
for step in "${steps[@]}"; do
  if ! declare -F "step_${step}" >/dev/null; then
    echo "Unknown step: ${step} (python satellite models llm services)" >&2
    exit 2
  fi
  # Checked before the long steps rather than at the end.
  if [[ "${step}" == services ]]; then
    if [[ ! -f .env ]] || grep -qE '^LLAMA_API_KEY=(change-me|[[:space:]]|$)|^HA_TOKEN=([[:space:]]|$)' .env; then
      echo "Restore .env from your backup first, or copy .env.example to .env and fill it in." >&2
      exit 1
    fi
  fi
done
for step in "${steps[@]}"; do
  echo "==> ${step}"
  "step_${step}"
done
echo "==> Done"
