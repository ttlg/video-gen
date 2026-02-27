#!/usr/bin/env python3
import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml


DEFAULT_PROVIDER = "fal"
DEFAULT_MODELS = {
    "fal": "fal-ai/kling-video/v3/standard/text-to-video",
    "veo": "veo-3.1-fast-generate-001",
}
KNOWN_MODELS = {
    "fal": [
        "fal-ai/kling-video/v3/standard/text-to-video",
        "fal-ai/kling-video/v2.5-turbo/pro/text-to-video",
        "fal-ai/veo2/image-to-video",
    ],
    "veo": [
        "veo-3.1-fast-generate-001",
        "veo-3.1-generate-preview",
    ],
}
PRICING_CATALOG = {
    "fal": {
        "fal-ai/kling-video/v3/standard/text-to-video": "n/a (see fal model page)",
        "fal-ai/kling-video/v2.5-turbo/pro/text-to-video": "n/a (see fal model page)",
        "fal-ai/veo2/image-to-video": "n/a (see fal model page)",
    },
    "veo": {
        "veo-3.1-fast-generate-001": "$0.10/s video, $0.15/s video+audio",
        "veo-3.1-generate-preview": "$0.20/s video, $0.40/s video+audio",
    },
}
DEFAULT_OUTPUT_ROOT = "~/Documents/Generated/video-gen"
DEFAULT_GCP_LOCATION = "us-central1"
DEFAULT_VEO_TOKEN_CACHE_PATH = "~/.cache/video-gen/veo-access-token.json"
TOKEN_REFRESH_MARGIN_SECONDS = 300


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat()


def slugify(text: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return value or "video-run"


def load_presets(presets_path: pathlib.Path):
    if not presets_path.exists():
        return {}
    with presets_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError("presets file is invalid")
        return data


def post_json(url: str, payload: dict, headers: dict, timeout: int = 300):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url=url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            body = res.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e.reason}") from e


def get_json(url: str, headers: dict, timeout: int = 300):
    req = urllib.request.Request(url=url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            body = res.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e.reason}") from e


def get_binary(url: str, timeout: int = 300):
    req = urllib.request.Request(url=url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            content_type = res.headers.get("Content-Type", "")
            return res.read(), content_type
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e.reason}") from e


def create_output_dir(root: str, project: str, provider: str, prompt: str):
    local_now = dt.datetime.now()
    day = local_now.strftime("%Y-%m-%d")
    stamp = local_now.strftime("%H%M%S")
    run_name = f"{stamp}-{slugify(prompt)[:40]}"
    path = pathlib.Path(os.path.expanduser(root)) / day / slugify(project) / slugify(provider) / run_name
    path.mkdir(parents=True, exist_ok=False)
    return path


def infer_ext(content_type: str):
    ct = (content_type or "").lower()
    if "webm" in ct:
        return "webm"
    return "mp4"


def _token_cache_path() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser(DEFAULT_VEO_TOKEN_CACHE_PATH))


def _read_cached_token() -> str:
    if os.getenv("VIDEO_GEN_DISABLE_TOKEN_CACHE", "").strip() == "1":
        return ""
    cache_path = _token_cache_path()
    if not cache_path.exists():
        return ""
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    token = (data.get("access_token") or "").strip()
    expires_at = float(data.get("expires_at_epoch", 0))
    now_epoch = dt.datetime.now(dt.timezone.utc).timestamp()
    if not token:
        return ""
    if expires_at <= now_epoch + TOKEN_REFRESH_MARGIN_SECONDS:
        return ""
    return token


def _write_cached_token(token: str, expires_at_epoch: float):
    if os.getenv("VIDEO_GEN_DISABLE_TOKEN_CACHE", "").strip() == "1":
        return
    if not token:
        return
    cache_path = _token_cache_path()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "access_token": token,
        "expires_at_epoch": float(expires_at_epoch),
        "updated_at": now_iso(),
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def get_fal_api_key() -> str:
    key = (
        os.getenv("FAL_API_KEY", "").strip()
        or os.getenv("FAL_KEY", "").strip()
        or os.getenv("fal_api_key", "").strip()
    )
    if not key:
        raise RuntimeError("FAL_API_KEY (or FAL_KEY / fal_api_key) is not set")
    return key


def extract_fal_video_url(body: dict):
    if not isinstance(body, dict):
        return None
    if isinstance(body.get("video"), dict) and body["video"].get("url"):
        return body["video"]["url"]
    videos = body.get("videos")
    if isinstance(videos, list):
        for v in videos:
            if isinstance(v, dict) and v.get("url"):
                return v["url"]
    if isinstance(body.get("output"), dict):
        out = body["output"]
        if isinstance(out.get("video"), dict) and out["video"].get("url"):
            return out["video"]["url"]
        vids = out.get("videos")
        if isinstance(vids, list):
            for v in vids:
                if isinstance(v, dict) and v.get("url"):
                    return v["url"]
    return None


def generate_with_fal(args):
    api_key = get_fal_api_key()
    submit_url = f"https://queue.fal.run/{args.model}"

    payload = {
        "prompt": args.prompt,
        "duration": args.duration,
        "aspect_ratio": args.aspect_ratio,
        "negative_prompt": args.negative_prompt or "",
    }
    # Some Kling models support native audio; if unsupported, backend ignores or errors.
    if args.generate_audio is not None:
        payload["generate_audio"] = bool(args.generate_audio)

    headers = {
        "Authorization": f"Key {api_key}",
        "Content-Type": "application/json",
    }

    submit_res = post_json(submit_url, payload, headers)
    request_id = submit_res.get("request_id")
    if not request_id:
        raise RuntimeError("fal request_id missing")

    status_url = submit_res.get("status_url") or f"{submit_url}/requests/{request_id}/status"
    response_url = submit_res.get("response_url") or f"{submit_url}/requests/{request_id}"

    deadline = time.time() + 1200
    last_status = None
    while time.time() < deadline:
        st = get_json(status_url, headers)
        last_status = st.get("status")
        if last_status == "COMPLETED":
            break
        if last_status in {"FAILED", "ERROR", "CANCELLED"}:
            raise RuntimeError(f"fal failed: {json.dumps(st, ensure_ascii=False)}")
        time.sleep(2)

    if last_status != "COMPLETED":
        raise RuntimeError("fal timeout")

    final_res = get_json(response_url, headers)
    body = final_res.get("response", final_res)
    video_url = extract_fal_video_url(body)
    if not video_url:
        raise RuntimeError("No video url returned from fal")

    video_bytes, content_type = get_binary(video_url)
    meta = {
        "provider": "fal",
        "model": args.model,
        "request_id": request_id,
        "video_url": video_url,
    }
    return video_bytes, content_type, meta, {"submit": submit_res, "final": final_res}


def get_access_token(cli_token: str = "") -> str:
    env_token = (
        (cli_token or "").strip()
        or (os.getenv("GOOGLE_OAUTH_ACCESS_TOKEN") or "").strip()
        or (os.getenv("VERTEX_ACCESS_TOKEN") or "").strip()
    )
    if env_token:
        return env_token
    cached_token = _read_cached_token()
    if cached_token:
        return cached_token
    # Prefer ADC/service account flow if google-auth is available.
    try:
        import google.auth
        from google.auth.transport.requests import Request

        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        creds.refresh(Request())
        token = (creds.token or "").strip()
        if token:
            expires_at = None
            if getattr(creds, "expiry", None):
                try:
                    expiry = creds.expiry
                    if getattr(expiry, "tzinfo", None) is None:
                        expiry = expiry.replace(tzinfo=dt.timezone.utc)
                    expires_at = expiry.timestamp()
                except Exception:
                    expires_at = None
            if not expires_at:
                expires_at = dt.datetime.now(dt.timezone.utc).timestamp() + 3300
            _write_cached_token(token, expires_at)
            return token
    except Exception:
        pass
    try:
        p = subprocess.run(
            ["gcloud", "auth", "print-access-token"],
            check=True,
            capture_output=True,
            text=True,
        )
    except Exception as e:
        raise RuntimeError(
            "Failed to get Vertex access token. Set --access-token/GOOGLE_OAUTH_ACCESS_TOKEN,"
            " or configure ADC via GOOGLE_APPLICATION_CREDENTIALS,"
            " or install gcloud and run `gcloud auth login`."
        ) from e
    token = p.stdout.strip()
    if not token:
        raise RuntimeError("Empty access token from gcloud")
    _write_cached_token(token, dt.datetime.now(dt.timezone.utc).timestamp() + 3300)
    return token


def extract_veo_video_bytes(resp: dict):
    # Tries common response shapes from predictLongRunning responses.
    # 1) response.videos[].bytesBase64Encoded
    response = resp.get("response", resp)
    videos = response.get("videos") if isinstance(response, dict) else None
    if isinstance(videos, list):
        for v in videos:
            if isinstance(v, dict) and v.get("bytesBase64Encoded"):
                return base64.b64decode(v["bytesBase64Encoded"]), v.get("mimeType", "video/mp4"), v.get("gcsUri")

    # 2) response.predictions[].video.bytesBase64Encoded
    preds = response.get("predictions") if isinstance(response, dict) else None
    if isinstance(preds, list):
        for p in preds:
            if isinstance(p, dict):
                video = p.get("video") or p.get("videos")
                if isinstance(video, dict) and video.get("bytesBase64Encoded"):
                    return base64.b64decode(video["bytesBase64Encoded"]), video.get("mimeType", "video/mp4"), video.get("gcsUri")

    # 3) output only in GCS URI
    if isinstance(videos, list):
        for v in videos:
            if isinstance(v, dict) and v.get("gcsUri"):
                return None, "video/mp4", v.get("gcsUri")

    return None, "video/mp4", None


def generate_with_veo(args):
    project = ((args.gcp_project or "") or (os.getenv("GOOGLE_CLOUD_PROJECT") or "")).strip()
    if not project:
        raise RuntimeError("Set --gcp-project or GOOGLE_CLOUD_PROJECT")
    location = ((args.gcp_location or "") or (os.getenv("GOOGLE_CLOUD_LOCATION") or DEFAULT_GCP_LOCATION)).strip()
    token = get_access_token(args.access_token)

    base_api = "https://aiplatform.googleapis.com"
    model_endpoint = f"projects/{project}/locations/{location}/publishers/google/models/{args.model}"
    predict_url = f"{base_api}/v1/{model_endpoint}:predictLongRunning"
    fetch_url = f"{base_api}/v1/{model_endpoint}:fetchPredictOperation"

    instance = {"prompt": args.prompt}
    parameters = {
        "aspectRatio": args.aspect_ratio,
        "sampleCount": args.sample_count,
        "durationSeconds": args.duration,
        "personGeneration": args.person_generation,
        "resolution": args.resolution,
    }
    if args.negative_prompt:
        parameters["negativePrompt"] = args.negative_prompt
    if args.seed is not None:
        parameters["seed"] = args.seed
    if args.storage_uri:
        parameters["storageUri"] = args.storage_uri

    payload = {
        "instances": [instance],
        "parameters": parameters,
    }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    op = post_json(predict_url, payload, headers)
    op_name = op.get("name")
    if not op_name:
        raise RuntimeError("Veo operation name missing")

    deadline = time.time() + 1800
    final = None
    while time.time() < deadline:
        cur = post_json(fetch_url, {"operationName": op_name}, headers)
        if cur.get("done") is True:
            final = cur
            break
        time.sleep(3)

    if final is None:
        raise RuntimeError("Veo operation timeout")
    if final.get("error"):
        raise RuntimeError(f"Veo failed: {json.dumps(final['error'], ensure_ascii=False)}")

    video_bytes, mime_type, gcs_uri = extract_veo_video_bytes(final)
    meta = {
        "provider": "veo",
        "model": args.model,
        "operation_name": op_name,
        "gcs_uri": gcs_uri,
    }
    return video_bytes, mime_type, meta, {"operation": final}


def cmd_presets_list(args):
    presets = load_presets(pathlib.Path(args.presets_file))
    if not presets:
        print("No presets found.")
        return 0
    for name, config in presets.items():
        provider = config.get("provider", "")
        model = config.get("model", "")
        duration = config.get("duration", "")
        aspect = config.get("aspect_ratio", "")
        print(f"- {name}: provider={provider}, model={model}, duration={duration}, aspect_ratio={aspect}")
    return 0


def cmd_models_list(args):
    del args
    for provider in ["fal", "veo"]:
        print(f"{provider}:")
        for model in KNOWN_MODELS.get(provider, []):
            price = PRICING_CATALOG.get(provider, {}).get(model, "n/a")
            print(f"  - {model}  [price: {price}]")
        print(f"  note: default={DEFAULT_MODELS[provider]}")
    return 0


def cmd_create(args):
    presets = load_presets(pathlib.Path(args.presets_file))
    preset = presets.get(args.preset, {}) if args.preset else {}

    provider = args.provider or preset.get("provider", DEFAULT_PROVIDER)
    if provider not in DEFAULT_MODELS:
        raise RuntimeError(f"Unsupported provider: {provider}")

    args.model = args.model or preset.get("model", DEFAULT_MODELS[provider])
    args.duration = int(args.duration or preset.get("duration", 5))
    args.aspect_ratio = args.aspect_ratio or preset.get("aspect_ratio", "16:9")
    args.negative_prompt = args.negative_prompt or preset.get("negative_prompt", "")

    if args.generate_audio is None:
        preset_audio = preset.get("generate_audio")
        if isinstance(preset_audio, bool):
            args.generate_audio = preset_audio

    args.sample_count = int(args.sample_count or preset.get("sample_count", 1))
    args.resolution = args.resolution or preset.get("resolution", "720p")
    args.person_generation = args.person_generation or preset.get("person_generation", "allow_adult")

    if provider == "fal":
        video_bytes, content_type, meta, raw_response = generate_with_fal(args)
    elif provider == "veo":
        video_bytes, content_type, meta, raw_response = generate_with_veo(args)
    else:
        raise RuntimeError(f"Unsupported provider: {provider}")

    output_dir = create_output_dir(args.output_dir, args.project, provider, args.prompt)

    video_path = None
    if video_bytes is not None:
        ext = infer_ext(content_type)
        video_path = output_dir / f"001.{ext}"
        video_path.write_bytes(video_bytes)

    prompt_record = {
        "prompt": args.prompt,
        "preset": args.preset,
        "provider": provider,
        "model": args.model,
        "duration": args.duration,
        "aspect_ratio": args.aspect_ratio,
        "negative_prompt": args.negative_prompt,
        "generate_audio": args.generate_audio,
        "sample_count": args.sample_count,
        "resolution": args.resolution,
        "person_generation": args.person_generation,
        "seed": args.seed,
        "storage_uri": args.storage_uri,
        "gcp_project": args.gcp_project,
        "gcp_location": args.gcp_location,
        "access_token": "<provided>" if args.access_token else "",
    }

    metadata_record = {
        "timestamp": now_iso(),
        "provider": provider,
        "model": args.model,
        "project": args.project,
        "output_dir": str(output_dir),
        "file": str(video_path) if video_path else None,
        "external_uri": meta.get("gcs_uri") if isinstance(meta, dict) else None,
    }

    (output_dir / "prompt.json").write_text(json.dumps(prompt_record, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "metadata.json").write_text(json.dumps(metadata_record, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.save_raw_response:
        (output_dir / "provider-response.json").write_text(
            json.dumps({"meta": meta, "response": raw_response}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(json.dumps(metadata_record, ensure_ascii=False, indent=2))
    return 0


def cmd_token(args):
    if args.provider != "veo":
        raise RuntimeError(f"Unsupported provider for token command: {args.provider}")
    token = get_access_token(args.access_token)
    print(token)
    return 0


def build_parser():
    here = pathlib.Path(__file__).resolve()
    default_presets = here.parent.parent / "presets.yml"

    parser = argparse.ArgumentParser(
        prog="video-gen",
        description="Video generation CLI with presets and reproducible outputs.",
    )
    parser.add_argument("--presets-file", default=str(default_presets), help="Path to presets YAML file")

    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="Generate video")
    create.add_argument("--prompt", required=True, help="Video prompt")
    create.add_argument("--preset", default="", help="Preset name from presets file")
    create.add_argument("--project", default="default", help="Project name for output path")
    create.add_argument("--provider", choices=["fal", "veo"], help="Provider")
    create.add_argument("--model", help="Model name")

    create.add_argument("--duration", type=int, help="Video duration in seconds")
    create.add_argument("--aspect-ratio", choices=["16:9", "9:16", "1:1"], help="Aspect ratio")
    create.add_argument("--negative-prompt", default="", help="Negative prompt")

    # fal-specific
    create.add_argument(
        "--generate-audio",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable/disable native audio generation on supported fal models",
    )

    # veo-specific
    create.add_argument("--sample-count", type=int, default=1, help="Number of samples (veo)")
    create.add_argument("--resolution", choices=["720p", "1080p"], default="720p", help="Resolution (veo)")
    create.add_argument(
        "--person-generation",
        choices=["allow_adult", "dont_allow"],
        default="allow_adult",
        help="Person generation policy (veo)",
    )
    create.add_argument("--seed", type=int, help="Random seed (veo)")
    create.add_argument("--storage-uri", help="GCS URI for output (veo)")
    create.add_argument("--gcp-project", help="Vertex AI project ID (veo, fallback: GOOGLE_CLOUD_PROJECT)")
    create.add_argument(
        "--gcp-location",
        default="",
        help=f"Vertex AI location (veo, fallback: GOOGLE_CLOUD_LOCATION, default: {DEFAULT_GCP_LOCATION})",
    )
    create.add_argument(
        "--access-token",
        help="OAuth access token for Vertex AI (veo, fallback: GOOGLE_OAUTH_ACCESS_TOKEN / gcloud auth print-access-token)",
    )

    create.add_argument("--output-dir", default=DEFAULT_OUTPUT_ROOT, help="Output root directory")
    create.add_argument("--save-raw-response", action="store_true", help="Save provider response JSON")
    create.set_defaults(handler=cmd_create)

    presets_list = sub.add_parser("presets-list", help="List presets")
    presets_list.set_defaults(handler=cmd_presets_list)

    models_list = sub.add_parser("models-list", help="List providers/models with pricing")
    models_list.set_defaults(handler=cmd_models_list)

    token = sub.add_parser("token", help="Print provider access token")
    token.add_argument("--provider", choices=["veo"], default="veo", help="Provider token type")
    token.add_argument(
        "--access-token",
        default="",
        help="Return this token as-is when provided (useful to verify wiring)",
    )
    token.set_defaults(handler=cmd_token)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.handler(args)
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
