# DropRouter for ComfyUI

Use hosted models from [DropRouter](https://droprouter.com) in [ComfyUI](https://github.com/Comfy-Org/ComfyUI). One key works with text, image and video models from many labs, and nothing runs on your GPU.

## Install

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/JaredStivala/comfyui-droprouter
```

Restart ComfyUI. There are no Python packages to install.

Create a key at [droprouter.com](https://droprouter.com/#api-keys) and paste it in **Settings > DropRouter**. ComfyUI keeps it in its settings file, which anyone who can open your ComfyUI can read. If you share your ComfyUI, set `DROPROUTER_API_KEY` before you start it instead.

## Nodes

They are in the **DropRouter** group. Each model menu is the live list.

| Node | Makes |
| --- | --- |
| DropRouter Text | Text from a prompt, with up to 8 images for models that can see |
| DropRouter Image | An image from text |
| DropRouter Edit Image | A changed image |
| DropRouter Video | A video from text |
| DropRouter Image to Video | A video from a first frame or reference image, and a last frame for some models |

- `max_price_usd` is the most to pay per image, or per second of video. At 0 the limit is the price listed now. If no supplier fits the limit, the node stops and nothing is charged.
- `run` makes a new result when you change it. ComfyUI reuses the last result while the inputs stay the same, so queueing twice doesn't pay twice.

## What it costs

DropRouter is a paid service with a prepaid balance. See [live prices](https://droprouter.com/models). New accounts can try any model with $1 of free credit, no card required, while credits last. The two nodes that upload an image need a topped-up balance.

The nodes never repeat a paid request on their own. If you press Cancel after a job has started, DropRouter may still finish and charge it.

## What it sends

- Your prompts and connected images go to `https://droprouter.com` with your key. DropRouter passes each request to a third-party supplier that runs the model. See [privacy](https://droprouter.com/#privacy).
- Edit Image and Image to Video upload the image first. For 20 minutes, anyone with its random address can open it, because the supplier fetches it from there.
- The nodes read the public model list at `https://droprouter.com/v1/models`, without your key.
- There is no telemetry, and the key is never saved in a workflow.

## Development

```bash
COMFYUI_PATH=/path/to/ComfyUI python -m pytest tests
```

DropRouter makes these nodes. They are not affiliated with ComfyUI or the companies that make the models.
