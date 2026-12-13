# Anima Prompt Builder

A small local web form that turns a Japanese scene description into a
well-structured English prompt for the **Anima** image model family
(Nova Anime AM / Anima Base), using a **local LLM** (Ollama) as the
translator/assembler. Everything runs on your own machine — no cloud
AI is involved, so the tool works with unrestricted local models and
can be freely redistributed.

## Why

Multi-character Anima prompts work best in a specific structure
("House Style v2", verified over several hundred test generations):

1. Quality prefix
2. Cast block — one sentence per character (appearance tags + name);
   for 3+ characters, an enumerated list ("4 girls in a row. From left
   to right: ...")
3. Pose-anchor tag (a canonical Danbooru tag, when one exists)
4. Action sentences with concrete body mechanics (which hand does
   what, contact points, posture), one action per sentence, with the
   position/ordinal as the subject
5. Reaction sentences — expressions live here, never in the cast block
6. Camera sentence
7. Background sentence, last (omitted when the background field is
   left empty)

Writing that by hand in English is slow. This tool lets you fill in a
Japanese form instead; the local LLM assembles the prompt following
the rules above.

## Requirements

- Python 3.10+ (standard library only — no pip installs)
- [Ollama](https://ollama.com) running locally, with a chat model
  pulled (developed and tested against Ollama 0.40.21). The page pre-selects the first model whose name contains
  both "abliterated" and "9b" (otherwise the first model in the
  list); you can pick any other installed model in the form. The
  structure rules were verified with a Qwen3.5-class 9B model —
  other models may follow them less strictly. Reasoning models are
  handled (thinking is disabled so the token budget is not eaten
  by the reasoning trace; models that ignore the option may still
  spend tokens on reasoning).
- Optional: ComfyUI with an Anima model, for the one-click
  "Generate" button (the prompt text itself can be copied anywhere).

## Quick start

```sh
ollama pull huihui_ai/qwen3.5-abliterated:9b   # or any chat model
python3 server.py
# open http://localhost:8077
```

`server.py` listens on **127.0.0.1:8077** (loopback only) and proxies:

- `/api/chat` → Ollama (`127.0.0.1:11434`)
- `/api/models` → Ollama model list
- `/api/cast` → your `cast.yaml` (see below)
- `/comfy/prompt`, `/comfy/history/...`, `/comfy/view` → ComfyUI
  (`127.0.0.1:8189`); only these routes are proxied

Configuration via environment variables: `HOST`, `PORT`, `OLLAMA`,
`COMFY`, `CAST_YAML`. In the default loopback mode the server also
validates the `Host` header (and `Origin` on writes) so other
websites open in your browser cannot drive it. Setting
`HOST=0.0.0.0` exposes the tool on your network — anyone who can
reach it can then use your Ollama and ComfyUI through it, and the
Host check is relaxed to match (clients use the machine's LAN
address) — so only do that on a trusted network.

### ComfyUI setup for the Generate button

The built-in generation graph expects ComfyUI on port 8189 with
these files (the standard Anima setup):

- `NovaAnimeAMV802B.safetensors` in `models/diffusion_models`
- `qwen_3_06b_base.safetensors` in `models/text_encoders`
- `qwen_image_vae.safetensors` in `models/vae`

Start ComfyUI accordingly, e.g. `python main.py --port 8189`, or
point the server elsewhere with `COMFY=http://127.0.0.1:8188`.
If the files are missing, ComfyUI reports an execution error and
the page shows it.

## Characters: cast.yaml

Character presets come from a `cast.yaml` file — the same format as
the companion tool [Cast Expand](https://github.com/saim0106/cast-expand):

```yaml
aria:
  name: "Aria"
  look: "a girl knight with long silver hair and blue eyes, wearing white and gold armor with a blue cape"
  height: 4
```

The server looks for it in this order:

1. `$CAST_YAML` (environment variable; a relative path resolves
   from the server's working directory. If it is set but the file
   does not exist, the page shows an error instead of silently
   falling back)
2. `cast.yaml` next to `server.py` (the bundled sample lives here,
   so on a fresh checkout it wins over the next entry)
3. `../cast/cast.yaml` relative to `server.py`

You can also load any YAML file directly in the browser with the
file picker on the page. Characters appear in the form in file
order, which is also their left-to-right order on screen.

Supported YAML subset (deliberately small — the same shape Cast
Expand uses): flat records, one per character id, with the fields
indented by two spaces; `name` and `look` as one-line plain,
single-quoted, or double-quoted strings, plus an optional integer
`height`. Multiline/folded values and nested structures are not
supported; unsupported lines are skipped and the page reports how
many.

## The form

- **Characters** (1–5): preset or custom name + English appearance
  text, plus an optional Japanese expression/reaction per character.
  Rows are ordered left to right.
- **Action** (Japanese): what the characters are doing. Name who does
  what; the builder turns it into body-mechanics sentences.
- **Background** (Japanese text input), **camera** selects
  (framing / viewpoint / lens-effect — values verified against the
  Danbooru tag dictionary), and a **pose anchor** select.
- **Build** → the finished English prompt (editable). **Copy**, or
  **Generate** to send it to ComfyUI (1344×768 for 1–2 characters,
  1664×832 for 3+, Nova AM graph).
- **Brain (backend)**: which LLM writes the prompt. *Auto* (default)
  uses Ollama for 1–3 characters and [Strata](https://github.com/Niko1221/Strata)
  for 4+, where a larger model keeps multi-character action
  attribution exact; you can also pin either engine. Strata is
  optional — if it is not running (OpenAI-compatible endpoint,
  default `http://127.0.0.1:8080`, override with the `STRATA`
  environment variable), Auto falls back to Ollama and says so.
  Before a Strata call the server unloads Ollama's models, because
  the two engines must not share one GPU.

## Accuracy notes (from a 5-scene check, 2026-12)

![A 3-character festival scene, built and generated by this tool](examples/festival.png)

*The festival scene from the check below: three characters, each
with their own action (shopping bag / pointing at a stall / eating
a candied apple), built from the Japanese form and generated as-is.*

- 1–2 character scenes: builds and images matched the input
  essentially every time, including item hand-overs.
- 3 characters: enumeration fixed action mix-ups between characters.
- 4+ characters: mostly correct, but a character who should *lie
  down* inside a "row" scene may end up seated — the model resists
  breaking the row. Split such scenes or accept a re-roll.
- "From behind" camera wording lands as a rear three-quarter view
  rather than a true back view.
- The builder is a drafting aid: the output is a strong first draft,
  not a guarantee. Small LLM translation slips are possible.

## License

MIT — see [LICENSE](LICENSE).
