# video-gen CLI

Generate videos from text prompts with:

- `fal` Kling models (`FAL_API_KEY`)
- Google Veo on Vertex AI (`project/location/access token`)

Access token is short-lived. The CLI can mint one automatically via ADC (`GOOGLE_APPLICATION_CREDENTIALS`) or `gcloud`.
Minted Veo tokens are cached and reused until shortly before expiry.

## Install

```bash
cd skills/video-gen/cli
python3 -m pip install --user -r requirements.txt
mkdir -p ~/.local/bin
ln -sfn "$(pwd)/bin/video-gen" ~/.local/bin/video-gen
```

## Setup

fal:

```bash
export FAL_API_KEY="..."
```

Veo / Vertex AI:

```bash
export GOOGLE_CLOUD_PROJECT="my-project"
export GOOGLE_CLOUD_LOCATION="us-central1"
gcloud auth login
# or export GOOGLE_OAUTH_ACCESS_TOKEN="..."
```

## Commands

```bash
video-gen --help
video-gen presets-list
video-gen models-list
video-gen create --help
video-gen token --provider veo
```

Token cache:

- path: `~/.cache/video-gen/veo-access-token.json`
- refresh margin: 5 minutes before expiry
- disable cache: `VIDEO_GEN_DISABLE_TOKEN_CACHE=1`

## Examples

fal Kling:

```bash
video-gen create \
  --provider fal \
  --model fal-ai/kling-video/v3/standard/text-to-video \
  --prompt "A cinematic drone shot over neon city at night" \
  --aspect-ratio 16:9 \
  --duration 5 \
  --negative-prompt "low quality, blur" \
  --save-raw-response
```

Veo (env-based project/location + gcloud token):

```bash
video-gen create \
  --provider veo \
  --model veo-3.1-fast-generate-001 \
  --prompt "Golden hour waves on a quiet beach" \
  --duration 4 \
  --aspect-ratio 16:9 \
  --storage-uri gs://my-bucket/veo-output
```

Veo (explicit Vertex args):

```bash
video-gen create \
  --provider veo \
  --prompt "Futuristic subway arriving in rain" \
  --gcp-project my-project \
  --gcp-location us-central1 \
  --access-token "$(gcloud auth print-access-token)"
```

Veo (auto token via ADC/service account key):

```bash
export GOOGLE_APPLICATION_CREDENTIALS="/path/to/service-account.json"
video-gen create \
  --provider veo \
  --model veo-3.1-fast-generate-001 \
  --prompt "Clouds moving over a mountain lake" \
  --gcp-project my-project \
  --gcp-location us-central1 \
  --duration 4
```

## Output

Default root:

`~/Documents/Generated/video-gen`

Each run writes:

- video file (`001.mp4` / `001.webm`) when returned as bytes
- `prompt.json`
- `metadata.json`
- `provider-response.json` (with `--save-raw-response`)
