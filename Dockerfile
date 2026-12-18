# ── Stage 1: builder ──────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /build

RUN python -m venv /venv
ENV PATH="/venv/bin:$PATH"

RUN pip install --upgrade pip

COPY pyproject.toml .

COPY src/ ./src/
COPY migrations/ ./migrations/
COPY tools/ ./tools/
COPY saas/ ./saas/
COPY benchmarks/ ./benchmarks/
COPY docker-entrypoint.sh ./

# Fix permissions on all copied files so they're world-readable in runtime
RUN find . -type f ! -perm -o=r -exec chmod a+r {} + && \
    find . -type d ! -perm -o=rx -exec chmod a+rx {} +

# ── CPU-ONLY TORCH (do not remove — this is ~2GB of image) ────────────────────────────────
# GLIENER2 depends on torch. The DEFAULT PyPI torch wheel BUNDLES THE FULL CUDA RUNTIME
# (nvidia-cudnn, cublas, nccl, ...): a 526 MB download and ~2.5 GB installed of GPU libraries
# that this deployment can NEVER use — the canonical deployment is a CPU-ONLY host by
# design (docker-compose.yml ships no GPU service). It is pure dead weight in every image,
# every layer, every pull, every deploy.
#
# Installing the CPU-only wheel FIRST satisfies the dependency, so the later `pip install -e .`
# resolves torch as already-present and never drags in the CUDA build.
# If a GPU box is ever added, override this ARG with the default index.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
ARG TORCH_VERSION=2.15.0
RUN pip install --no-cache-dir torch==${TORCH_VERSION} --index-url ${TORCH_INDEX_URL}

# Install base + api dependencies (includes redis for re_embedder)
# Editable install needs the source directories copied above.
RUN pip install --no-cache-dir -e . && pip install --no-cache-dir ".[api]"

# Fail LOUD if a CUDA build sneaks back in: a GPU torch on a CPU-only host is 2GB of dead
# weight, and silently tolerating it is how it got here in the first place.
RUN python -c "import torch, sys; v=torch.__version__; print('torch', v);     sys.exit('FATAL: CUDA torch installed on a CPU-only image (' + v + ')') if '+cu' in v or torch.version.cuda else print('CPU-only torch OK')"

# ── BAKED MODEL CACHE ROOT — declared ONCE per stage, every loader reads the env ───────────
# The runtime process is NON-ROOT (`USER faultline`, runtime stage). Every model cache must
# therefore live under ONE neutral, world-readable root that is NOT keyed on $HOME, because:
#   * `/root` is `drwx------` on python:3.11-slim — a non-root user cannot even TRAVERSE it, so
#     a cache baked at `/root/.cache/...` is EACCES for the runtime user regardless of the modes
#     of anything beneath it (a `chmod -R` on `/root/.cache` never touches `/root` itself).
#   * huggingface_hub resolves its cache from `HF_HOME`, which "Defaults to ~/.cache/huggingface
#     unless XDG_CACHE_HOME is set"; the hub cache is `HF_HUB_CACHE`, "Defaults to $HF_HOME/hub"
#     (https://huggingface.co/docs/huggingface_hub/en/package_reference/environment_variables).
#     `adduser --system --no-create-home` gives the runtime user HOME=/nonexistent, so an
#     $HOME-keyed cache silently resolves to a DIFFERENT directory for the runtime user, and
#     `HF_HUB_OFFLINE=1` then refuses to download ("If no cache file is detected, an error is
#     raised") — the GLiNER2 load fails at startup, not at build.
#   * Fixing modes AFTER the COPY with `chmod -R` is an overlayfs COPY-UP: "all OverlayFS copy_up
#     operations copy the entire file, even if the file is large and only a small part of it's
#     being modified" (https://docs.docker.com/engine/storage/drivers/overlayfs-driver/) — the
#     whole ~1.3 GB model cache is duplicated into a new layer. Permissions are therefore fixed
#     HERE, in the builder, BEFORE the single runtime COPY; the runtime stage never chmods.
# The root is an ARG→ENV so it is declared once and every consumer reads the env (embedder.py
# reads FASTEMBED_CACHE_PATH; huggingface_hub/transformers/gliner2 read HF_HOME; nltk reads
# NLTK_DATA). It is RE-DECLARED in the runtime stage — builder ENVs do NOT carry (see the
# SPACY_MODEL note below) — and both stages MUST agree or the baked cache is orphaned.
ARG FL_CACHE_ROOT=/opt/faultline/cache
ENV FL_CACHE_ROOT=${FL_CACHE_ROOT}
ENV HF_HOME=${FL_CACHE_ROOT}/huggingface
ENV FASTEMBED_CACHE_PATH=${FL_CACHE_ROOT}/fastembed
ENV NLTK_DATA=${FL_CACHE_ROOT}/nltk_data
RUN mkdir -p "${HF_HOME}" "${FASTEMBED_CACHE_PATH}" "${NLTK_DATA}"

# Pre-download the GLiNER2 model while gliner2 is on PATH via the venv. The hub cache lands under
# $HF_HOME/hub (see above) — the SAME path the runtime stage points HF_HOME at.
RUN python -c "from gliner2 import GLiNER2; GLiNER2.from_pretrained('fastino/gliner2-base-v1')"

# Pre-download the fastembed model for local CPU embeddings (avoids hitting external LLM).
# Model id is PARAMETRIZED (no hardcoded literal) — config owns it; ENV propagates to runtime
# so the baked cache matches what _get_local_embedder() loads. Cache dir = FASTEMBED_CACHE_PATH
# (declared above, under FL_CACHE_ROOT).
ARG FASTEMBED_MODEL=nomic-ai/nomic-embed-text-v1.5
ENV FASTEMBED_MODEL=${FASTEMBED_MODEL}
RUN python -c "import os; from fastembed import TextEmbedding; TextEmbedding(os.environ['FASTEMBED_MODEL'])"

# BAKE the spaCy linguistic-layer model into the image (NO runtime `spacy download`).
# The model name is PARAMETRIZED (no hardcoded literal in the RUN line) — config owns it.
# Default `en_core_web_sm` — the VALIDATED model the spine dependency chains are tuned to.
# (`en_core_web_md` was A/B-tested and shifts the inchoative/compound-anchor arcs, breaking the
# chains — opt-in only, NOT the default; re-tune the chains before switching.) All shipped models
# are PINNED, py3-none-any (Python-version-independent) GitHub-release wheels → install as normal
# packages into /venv, carried over by the venv COPY below. spaCy itself comes from pyproject
# (spacy>=3.7,<3.9 → 3.8.x). If this model is ever missing/unset, linguistics.py no-ops.
# Override at build with `--build-arg SPACY_MODEL=en_core_web_md` (re-tune chains first).
ARG SPACY_MODEL=en_core_web_sm
ARG SPACY_MODEL_VERSION=3.8.0
ENV SPACY_MODEL=${SPACY_MODEL}
RUN pip install --no-cache-dir \
    "https://github.com/explosion/spacy-models/releases/download/${SPACY_MODEL}-${SPACY_MODEL_VERSION}/${SPACY_MODEL}-${SPACY_MODEL_VERSION}-py3-none-any.whl"
# Fail the build loudly if the linguistic-layer model isn't loadable (catch a bad bake at build).
RUN python -c "import spacy, os; m=os.environ['SPACY_MODEL']; spacy.load(m, disable=['ner']); print('spaCy', m, 'baked OK')"
