import base64
import json
import logging
from dataclasses import dataclass

import httpx

from app.errors import UserFacingError

logger = logging.getLogger("readframe.gemini")

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

PAINTERLY_STYLES = frozenset({"museum_oil", "impressionism", "watercolor", "ink_wash"})

STYLE_PRESETS: dict[str, str] = {
    "auto": (
        "Choose a cohesive, gallery-worthy fine-art visual language tailored to this novel—either "
        "expressive impasto museum oil painting on coarse woven linen, sun-drenched impressionism, "
        "or full-frame 65mm analog cinema photography with rich natural tonal separation."
    ),
    "museum_oil": (
        "Expressive, museum-grade oil painting on coarse woven linen canvas in the tradition of J.M.W. Turner, "
        "Caspar David Friedrich, Vilhelm Hammershøi, and Edward Hopper: bold, loose impasto brushwork where edges and "
        "secondary details dissolve naturally into light, mist, and shadow; restrained mineral pigments, luminous midtones, "
        "three clear tonal masses readable from across a room, matte gallery finish. NEVER crisp architectural illustration, "
        "never overly tidy storybook diorama."
    ),
    "impressionism": (
        "Sun-drenched museum-grade Impressionist oil painting in the tradition of Claude Monet and Joaquín Sorolla: "
        "luminous broken brushwork, vibrant warm sunlit highlights and cool violet-blue shadows, airy radiant atmosphere, "
        "rich painterly texture touching all four edges of the 16:9 canvas with zero borders."
    ),
    "cinema_65mm": (
        "Authentic full-frame 16:9 65mm IMAX art-house cinema still on Kodak Vision3 film stock (inspired by Roger Deakins, "
        "Emmanuel Lubezki, and Greig Fraser): luminous natural daylight or storm light, subtle analog grain, "
        "bold negative space, unmistakable real-world materiality, zero CGI sheen, strictly no letterbox bars."
    ),
    "bw_fine_art": (
        "Timeless museum-grade black-and-white analog silver-gelatin fine-art photography in the tradition of Ansel Adams "
        "and Fan Ho: luminous tonal range from deep velvety blacks to glowing silver highlights, dramatic raking sunlight "
        "and geometric shadows, authentic subtle medium-format film grain, edge-to-edge full-bleed 16:9 photograph."
    ),
    "watercolor": (
        "Poetic full-bleed fine-art watercolor painting: luminous translucent pigment washes, expressive wet-on-wet "
        "atmospheric bleeding, generous negative space, refined natural pigments filling the entire 16:9 frame edge-to-edge "
        "with zero paper border or white margin."
    ),
    "ink_wash": (
        "Minimalist full-bleed sumi-e monochrome ink wash painting with one luminous selective mineral indigo or ochre wash: "
        "expressive dry-brush ink strokes, stark poetic clarity, pigment and tone extending completely to all four edges "
        "of the 16:9 canvas with zero paper margin or border."
    ),
}

COMPOSITION_MODES: dict[str, str] = {
    "expansive_world": (
        "EXPANSIVE ATMOSPHERIC WORLD: Let monumental landscape, ocean, desert, weather, sky, or grand exterior architecture "
        "dominate the frame with extraordinary depth and luminous natural light. Human presence, if any, is tiny, quiet, "
        "or seen in silhouette/distance."
    ),
    "architectural_threshold": (
        "MONUMENTAL THRESHOLD & OUTWARD VIEW: Frame an atmospheric interior or courtyard opening OUT toward the vast world "
        "(ocean, storm clouds, horizon, desert), letting sweeping natural daylight, reflections, and scale dominate."
    ),
    "minimalist_interior": (
        "MINIMALIST MASTER INTERIOR (HAMMERSHØI / HOPPER / VERMEER): Radical emptiness and quiet stillness—80% bare wall, "
        "floor, shadow, and one breathtaking slash of natural light from a window or open doorway, at most ONE quiet "
        "back-turned figure or ONE meaningful object. Strictly NO furniture checklists and NO dialogue staging."
    ),
    "poetic_perspective": (
        "UNCONVENTIONAL PERSPECTIVE & LIGHT STUDY: Use an unexpected vantage point (high overlook, reflection on wet stone/water, "
        "bold geometric horizon) with luminous tonal contrast and museum-grade restraint."
    ),
}


@dataclass(frozen=True)
class SceneBrief:
    scene_title: str
    scene_tag: str
    image_prompt: str
    updated_continuity_note: str
    emotional_hinge: str = ""
    composition_type: str = ""
    should_skip: bool = False
    skip_reason: str = ""


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    mime_type: str
    model_used: str = ""


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        text_model: str,
        image_model: str,
        oil_image_model: str | None = None,
    ) -> None:
        self.api_key = api_key
        self.text_model = text_model
        self.image_model = image_model
        self.oil_image_model = oil_image_model or image_model

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        # Pass the key strictly via header so HTTP request logs never expose ?key=...
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def select_image_model(self, style: str) -> str:
        if style in PAINTERLY_STYLES:
            return self.oil_image_model
        return self.image_model

    def _loggable_body(self, resp: httpx.Response) -> str:
        # Google may quote the API key in its error message.
        return resp.text.replace(self.api_key, "[API key]")[:400]

    async def build_scene_brief(
        self,
        *,
        book_title: str,
        author: str,
        passage: str,
        style: str,
        continuity_note: str,
        composition_mode: str | None = None,
        recent_descriptions: list[str] | None = None,
        allow_skip: bool = False,
    ) -> SceneBrief:
        if not self.api_key:
            raise UserFacingError("GEMINI_API_KEY is not configured")

        style_instruction = STYLE_PRESETS.get(style, style)
        comp_instruction = (
            COMPOSITION_MODES[composition_mode]
            if composition_mode and composition_mode in COMPOSITION_MODES
            else (
                "Choose the single strongest gallery composition—favoring expansive worlds, weather, sky, and monumental "
                "architecture, OR a radically minimalist Hammershøi/Hopper interior dominated by empty space and natural light. "
                "Vary outdoor vs. interior and framing cleanly from recent artworks."
            )
        )
        recent_block = (
            "\n".join(f"- {d}" for d in recent_descriptions[-8:])
            if recent_descriptions
            else "(none yet)"
        )
        skip_instruction = (
            "SKIP OPTION ENABLED: Set should_skip=true ONLY if this passage is pure uninspired indoor exposition/dialogue "
            "with no strong visual or emotional shift compared to the most recent artwork—keeping a great previous painting "
            "on the wall is better than replacing it with a mediocre one. Otherwise set should_skip=false."
            if allow_skip
            else "Always set should_skip=false (user explicitly requested an image now)."
        )

        system_prompt = (
            "You are a visionary museum curator creating breathtaking, unmistakably human-made 16:9 wall art "
            "for a matte Samsung The Frame living-room display, synced to a reader's current spot in a novel.\n\n"
            "ULTIMATE QUALITY BAR:\n"
            "'Would someone happily leave this framed on their living-room wall for a whole month even if the app stopped updating tomorrow?'\n\n"
            "CRITICAL RULES (LESS IS DRAMATICALLY MORE):\n"
            "1. CONCISE, POETIC PROMPTS ONLY: Keep image_prompt between 550 and 850 characters (3–5 evocative sentences). "
            "Over-stuffed 2000-character prompts with 10+ listed objects turn paintings into stiff storybook dioramas!\n"
            "2. MAX 1–2 FOCAL ELEMENTS: Pick ONE emotional hinge and at most 1–2 concrete visual anchors from the passage. "
            "Let mist, sky, shadow, brushwork, and generous negative space carry the rest—NEVER list a room's furniture inventory.\n"
            "3. GREAT INTERIORS ARE ALLOWED, BUT ONLY WITH RADICAL MINIMALISM: If you depict an interior, think Vilhelm Hammershøi, "
            "Edward Hopper, or Vermeer—80% quiet empty wall, floor, and dramatic natural light, at most ONE solitary figure "
            "(seen from behind or half in shadow) or ONE quiet architectural threshold. NEVER stage two people acting out dialogue "
            "or cram beds, sofas, shelves, and props into one tidy diorama.\n"
            "4. PAINTERLY DISSOLUTION (for painted styles): Describe broad, loose, tactile impasto brushwork where secondary details "
            "dissolve into atmosphere—never crisp CAD-like stonework or evenly lit outlines. Never describe eye colors or tiny "
            "facial details on small or distant figures (leave their faces naturally in shadow or silhouette).\n"
            "5. DESIGN FOR THE SOFA (3 METERS AWAY): 2–3 bold, clearly separated tonal masses with luminous midtones and restrained "
            "mineral color harmony.\n"
            "6. STRICT ANTI-REPETITION: Check the recent scene tags below and actively avoid repeating the same setting/framing.\n"
            "7. COMPACT CONTINUITY NOTE (<= 480 chars): REWRITE updated_continuity_note fresh every time (never append endlessly!) "
            "as a crisp 3-sentence visual identity: current world/location, light & mineral color palette, and 2–3 recurring "
            "material/architectural traits. NEVER store minor props or plot summaries.\n"
            "8. STRICT NO-SPOILERS & ZERO TEXT: Only use what has already been read; strictly no text, letters, borders, or frames. "
            "If the passage contains violence or weaponry, abstract it into serene atmospheric tension, landscape, or light.\n"
            f"9. {skip_instruction}\n\n"
            "Return ONLY valid JSON matching the schema."
        )

        user_prompt = (
            f"Book: {book_title} ({author})\n"
            f"Visual language:\n{style_instruction}\n\n"
            f"Compositional guidance:\n{comp_instruction}\n\n"
            f"Recent artworks already shown (do NOT repeat their setting or framing):\n{recent_block}\n\n"
            f"Current book visual identity (rewrite cleanly <= 480 chars if setting evolves):\n"
            f"{continuity_note or '(none yet - establish a refined, cohesive color palette and material identity)'}\n\n"
            f"Passage just read:\n---\n{passage}\n---"
        )

        url = f"{GEMINI_API_BASE}/{self.text_model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": {
                    "type": "OBJECT",
                    "properties": {
                        "should_skip": {"type": "BOOLEAN"},
                        "skip_reason": {"type": "STRING"},
                        "emotional_hinge": {"type": "STRING"},
                        "composition_type": {"type": "STRING"},
                        "scene_title": {"type": "STRING"},
                        "scene_tag": {
                            "type": "STRING",
                            "description": "Compact tag: 'outdoor|interior | subject | framing | palette'",
                        },
                        "image_prompt": {
                            "type": "STRING",
                            "description": "Concise 550-850 character evocative visual prompt",
                        },
                        "updated_continuity_note": {
                            "type": "STRING",
                            "description": "Rewritten compact visual identity, max 480 chars",
                        },
                    },
                    "required": [
                        "should_skip",
                        "skip_reason",
                        "emotional_hinge",
                        "composition_type",
                        "scene_title",
                        "scene_tag",
                        "image_prompt",
                        "updated_continuity_note",
                    ],
                },
                "temperature": 0.75,
            },
        }

        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, headers=self._headers(), json=payload)
            if resp.status_code >= 400:
                logger.warning("Gemini text API error: %s", self._loggable_body(resp))
                raise UserFacingError(f"Gemini text API error {resp.status_code}")
            data = resp.json()

        raw_text = ""
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                if "text" in part:
                    raw_text += part["text"]

        parsed = json.loads(raw_text)
        if isinstance(parsed, list) and parsed:
            parsed = parsed[0]
        if not isinstance(parsed, dict):
            logger.warning("Unexpected Gemini brief JSON shape: %s", raw_text[:200])
            raise UserFacingError("Gemini returned an unexpected scene description")

        return SceneBrief(
            scene_title=str(parsed.get("scene_title") or "Szene").strip()[:120],
            scene_tag=str(parsed.get("scene_tag") or "").strip()[:160],
            image_prompt=str(parsed.get("image_prompt") or "").strip(),
            updated_continuity_note=str(
                parsed.get("updated_continuity_note") or continuity_note
            ).strip()[:520],
            emotional_hinge=str(parsed.get("emotional_hinge") or "").strip()[:300],
            composition_type=str(parsed.get("composition_type") or "").strip()[:80],
            should_skip=bool(parsed.get("should_skip", False)) if allow_skip else False,
            skip_reason=str(parsed.get("skip_reason") or "").strip()[:200],
        )

    async def _call_image_endpoint(
        self,
        *,
        model: str,
        prompt: str,
        aspect_ratio: str,
        image_size: str,
    ) -> GeneratedImage | None:
        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        full_prompt = (
            f"{prompt}\n\n"
            "CRITICAL FRAMING: Edge-to-edge full-bleed 16:9 composition where paint, sky, and scenery touch all four outer "
            "pixel edges of the image. Strictly NO paper margins, NO cream or white borders, NO mattes, NO black letterbox bars, "
            "NO picture frames, NO text, NO signatures, and NO watermarks."
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": full_prompt}]}],
            "generationConfig": {
                "responseModalities": ["TEXT", "IMAGE"],
                "imageConfig": {
                    "aspectRatio": aspect_ratio,
                    "imageSize": image_size,
                },
            },
        }
        async with httpx.AsyncClient(timeout=150.0) as client:
            resp = await client.post(url, headers=self._headers(), json=payload)
            if resp.status_code >= 400:
                logger.warning("Gemini image API error: %s", self._loggable_body(resp))
                raise UserFacingError(f"Gemini image API error ({model}) {resp.status_code}")
            data = resp.json()

        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                    return GeneratedImage(
                        data=base64.b64decode(inline["data"]),
                        mime_type=mime,
                        model_used=model,
                    )
        return None

    async def generate_image(
        self,
        *,
        prompt: str,
        style: str = "auto",
        aspect_ratio: str = "16:9",
        image_size: str = "2K",
    ) -> GeneratedImage:
        if not self.api_key:
            raise UserFacingError("GEMINI_API_KEY is not configured")

        model = self.select_image_model(style)
        result = await self._call_image_endpoint(
            model=model,
            prompt=prompt,
            aspect_ratio=aspect_ratio,
            image_size=image_size,
        )
        if result is not None:
            return result

        # One calm landscape/architecture fallback retry if the initial prompt triggered a safety block.
        logger.warning(
            "Gemini image model (%s) returned no image; retrying with softened atmospheric framing.",
            model,
        )
        softened = (
            f"Serene, peaceful architectural and landscape atmosphere without conflict or people: "
            f"{STYLE_PRESETS.get(style, style)} Mood inspired by: {prompt[:300]}"
        )
        retry = await self._call_image_endpoint(
            model=model,
            prompt=softened,
            aspect_ratio=aspect_ratio,
            image_size=image_size,
        )
        if retry is not None:
            return retry

        raise UserFacingError(f"Gemini image model ({model}) returned no image data after retry.")
