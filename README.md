# Tela Studio

A local web page for [tela](https://github.com/sfumato-ai/tela), the MiniMax-H3 image and video engine. It queues one `tela render` at a time, keeps uploads next to the job, and shows the PNG or MP4 when the render finishes.

The page runs on your machine and talks to the `tela` binary already on your PATH. It does not download model weights.

## Modes

| Mode | Checkpoint | What you provide |
|---|---|---|
| Still | `minimax-h3-image-int4.safetensors` | A prompt |
| Reference | same image checkpoint | A prompt and one reference image |
| Video | `minimax-h3-fl2va-int4.safetensors` | A prompt. Opening and closing frames are optional. 73 or 124 frames. |
| Swap | `minimax-h3-ref2va-int4.safetensors` | A character image and an optional motion guide. A guide also supplies the audio. |

Swap does not load a LoRA. Add one in `server.py` if you have `pika_h3_flex_ref2va_v1_bf16.safetensors` in `~/.tela/models/loras`.

## Requirements

- [tela](https://github.com/sfumato-ai/tela) v0.4 or newer on `PATH`, with an NVIDIA driver that supports it
- `ffmpeg` on `PATH` (used for video posters)
- The MiniMax-H3 weights tela expects under `~/.tela/models` (text encoder, video VAE, audio VAE, Ostris image VAE, and the INT4 checkpoints for the modes you use)
- Python 3.11 or newer

`tela doctor` should report the GPU as supported and the weights as present before you generate.

## Run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

Open http://127.0.0.1:8780

On macOS or Linux, use `.venv/bin/python` instead of `.venv\Scripts\python.exe`.

The VRAM cap defaults to `6gb`, which matches a 6 GB laptop GPU. On a larger card, set it before starting the server:

```powershell
$env:TELA_VRAM_BUDGET = "16gb"
.\.venv\Scripts\python.exe server.py
```

Accepted values are the ones `tela` accepts, such as `6gb`, `8gb`, `12gb`, `16gb`, and `24gb`.
