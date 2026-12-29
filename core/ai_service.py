import os
import io
import re
import random
import base64
import uuid
from collections import Counter
import requests
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from openai import AzureOpenAI
try:
    from PIL import Image
except ImportError:
    pass

# 10 distinct agency-grade visual & background styles tagged by tone ("light" or "dark")
# so we can automatically pick logo-contrasting backgrounds with rich variety
IMAGE_STYLES = [
    (
        "swiss_editorial_light",
        "light",
        "Agency-grade Swiss editorial graphic poster on a clean matte off-white or warm stone background, generous negative space, sleek minimalist geometric/glass visual element, crisp modern sans-serif typography."
    ),
    (
        "cool_studio_mist",
        "light",
        "Ultra-clean minimalist commercial studio aesthetic on a soft cool alabaster / pale sky-mist backdrop, delicate natural shadows, refined frosted-glass or metallic focal object, airy modern Apple-like polish."
    ),
    (
        "warm_linen_editorial",
        "light",
        "Contemporary magazine editorial still-life on a warm cream, sand, or soft beige architectural surface with gentle golden-hour sunlight shadows, clean uncluttered composition, high-end agency finish."
    ),
    (
        "crisp_pastel_saas",
        "light",
        "Modern SaaS brand creative on a refined soft ice-blue or pale lavender-gray matte canvas, clean minimal 3D glass/light visual centerpiece, sharp margins, Stripe/Linear campaign quality."
    ),
    (
        "architectural_white_grid",
        "light",
        "Clean B2B agency split-layout design on a bright matte alabaster and soft pearl-gray backdrop, subtle architectural light lines, crisp minimal focal graphic, abundant breathing room."
    ),
    (
        "dark_luxury_obsidian",
        "dark",
        "High-end dark-mode enterprise brand creative on a deep matte obsidian/charcoal background with a subtle refined light beam or frosted glass centerpiece, crisp high-contrast white typography."
    ),
    (
        "midnight_navy_billboard",
        "dark",
        "Contemporary luxury brand billboard on a deep midnight navy matte architectural surface with soft directional rim lighting and clean geometric shadow play, editorial polish."
    ),
    (
        "deep_emerald_studio",
        "dark",
        "Sophisticated dark forest-emerald and deep slate studio aesthetic, subtle sculpted lighting on a sleek minimalist focal form, refined matte texture, premium executive feel."
    ),
    (
        "dark_indigo_glass",
        "dark",
        "Sleek modern tech brand visual on a rich deep indigo-charcoal backdrop, subtle translucent glass/light refraction motif symbolizing clarity and speed, ultra-clean dark UI aesthetic."
    ),
    (
        "charcoal_spotlight",
        "dark",
        "Dramatic minimalist studio photography on a deep matte graphite-charcoal backdrop with a single crisp directional spotlight highlighting a clean conceptual object, generous dark negative space."
    ),
]

# Diverse pool of typography & headline layouts (randomly varied so batches never feel repetitive)
TYPOGRAPHY_FORMATS = [
    ("short_hero_headline", "Short Hero Headline Only: ONE large, bold, ultra-short 2-to-3 word punchline in prominent display typography (no sub-headline)."),
    ("headline_with_subheadline", "Headline + Sub-headline: A bold 3-to-4 word main headline with ONE smaller, clean 6-to-9 word sub-headline directly underneath."),
    ("long_editorial_headline", "Long Editorial Statement: ONE longer, conversational 6-to-9 word statement wrapped cleanly across 2-3 lines (no sub-headline)."),
    ("eyebrow_plus_headline", "Eyebrow Tag + Headline: A tiny uppercase 2-word eyebrow label above a bold 3-to-4 word headline and a crisp 1-line tagline below."),
    ("centered_poster_headline", "Centered Poster Layout: Center-aligned bold 3-to-5 word headline in the upper-center with a subtle supporting tagline underneath."),
    ("bottom_anchored_headline", "Bottom-Anchored Bold Headline: Visual centerpiece in the upper/middle area with a bold 3-to-5 word headline anchored cleanly near the lower-left (leaving bottom-left edge clear for URL)."),
    ("two_tone_emphasis", "Two-Tone Emphasis Headline: A 4-to-6 word headline where 1-2 key words are highlighted in a crisp accent color for instant visual pop."),
    ("metric_callout", "Big Benefit Callout: A bold, oversized focal phrase or metric (e.g. '24/7' or 'Zero Delays') paired with a clean 4-to-6 word supporting line."),
    ("minimal_caption_layout", "Ultra-Minimal Visual Focus: Let the sleek visual dominate 80% of the frame, with a refined, understated 3-to-4 word headline tucked cleanly in open space."),
    ("editorial_quote_style", "Clean Editorial Card: A crisp, magazine-style 5-to-8 word takeaway statement with generous margins and balanced negative space."),
]

def extract_preferred_image_style(approved_posts) -> str:
    """
    Infers the user's preferred visual style from previously approved posts'
    media URLs (encoded as _s<idx>_) and topics.
    """
    style_counts = Counter()
    approved_topics = []
    for post in approved_posts:
        if getattr(post, "topic", None):
            approved_topics.append(post.topic)
        media_url = getattr(post, "media_url", None) or ""
        match = re.search(r"_s(\d+)_", media_url)
        if match:
            idx = int(match.group(1))
            if 0 <= idx < len(IMAGE_STYLES):
                style_counts[idx] += 1

    parts = []
    if style_counts:
        top_styles = [IMAGE_STYLES[idx][2] for idx, _ in style_counts.most_common(2)]
        parts.append(
            f"The user strongly prefers this visual style from past approvals: {' '.join(top_styles)} "
            "Blend this preferred lighting, color mood, and polish into the composition."
        )
    if approved_topics:
        parts.append(f"Past approved themes: {', '.join(approved_topics[:3])}.")
    return " ".join(parts) if parts else None

def analyze_logo_colors(logo_bytes: bytes = None, logo_path: str = None) -> tuple:
    """
    Analyzes the brand logo's brightness using Pillow and returns
    (preferred_bg_tone, top_right_guidance), where preferred_bg_tone is
    'light' (for dark logos), 'dark' (for light logos), or 'any' (for colorful logos).
    """
    try:
        if logo_bytes:
            img = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
        elif logo_path and os.path.exists(logo_path):
            img = Image.open(logo_path).convert("RGBA")
        else:
            return ("any", "")

        img.thumbnail((64, 64))
        pixels = [p for p in img.getdata() if p[3] >= 128]
        if not pixels:
            return ("any", "")

        avg_lum = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b, _ in pixels) / len(pixels)

        if avg_lum < 110:
            return (
                "light",
                "TOP-RIGHT CORNER BACKGROUND: Leave the top-right corner 100% BLANK and EMPTY "
                "with a clean, solid light/bright background (soft off-white or pale neutral). Do NOT draw any mark or icon there."
            )
        elif avg_lum > 175:
            return (
                "dark",
                "TOP-RIGHT CORNER BACKGROUND: Leave the top-right corner 100% BLANK and EMPTY "
                "with a clean, solid dark/deep background (deep charcoal or midnight navy). Do NOT draw any mark or icon there."
            )
        else:
            return (
                "any",
                "TOP-RIGHT CORNER BACKGROUND: Leave the top-right corner 100% BLANK and EMPTY "
                "with a clean, solid high-contrast neutral background (either crisp off-white or deep matte charcoal). Do NOT draw any mark or icon there."
            )
    except Exception as e:
        print(f"Logo color analysis skipped: {e}")
        return ("any", "")

def generate_post_content(prompt: str) -> str:
    endpoint_url = os.environ.get("ENDPOINT_URL", "").strip()
    api_key = os.environ.get("OPENAI_API_KEY")
    
    # Check if this is an Azure OpenAI key
    if endpoint_url and 'azure.com' in endpoint_url:
        client = AzureOpenAI(
            api_key=api_key,
            api_version="2023-12-01-preview",
            azure_endpoint=endpoint_url
        )
        # Note: In Azure, 'model' must match your exact deployment name.
        model_name = "gpt-4o-mini"
        
        response = client.chat.completions.create(
            model=model_name,
            messages=[
                # {"role": "system", "content": (
                #     "You are a top-tier expert social media manager, creative director, and copywriter. "
                #     "Your goal is to write highly engaging, human-like social media posts that convert and drive engagement. "
                #     "You will be provided with information from a brand setup and a PDF document. You MUST use all the relevant details and context provided in these documents to generate the content. "
                #     "When asked to generate multiple options, you must ensure they are highly diverse: use different hooks (questions, statements, statistics), vary the pacing, and try different emotional angles. "
                #     "CRITICAL: Do NOT use any markdown formatting. Do NOT use bullet points, hyphens (-), or dashes for lists. Write in natural flowing paragraphs. "
                #     "Do NOT sound like an AI. Completely avoid AI buzzwords like 'Unlock', 'Dive in', 'In today\\'s digital landscape', 'Elevate', or 'Discover'. Keep the tone conversational, authentic, and natural. "
                #     "STRICT RULE: If generating multiple options, you MUST separate each option strictly with the string '---OPTION---' on a new line. Do NOT output labels like 'Option 1' or 'Variation 2'. "
                #     "STRICT RULE: Output ONLY the raw post content. NEVER include conversational filler like 'Here are your posts', 'Sure', or 'You\\'re welcome!'. Start the first post immediately."
                # )},
                {"role": "system", "content": (
                    "You are an expert Social Media Copywriter who writes clear, engaging, human-like social media posts. "
                    "You will be provided with information from a brand setup and a PDF document. Use the relevant details to write helpful, relatable posts. "
                    "LANGUAGE RULE: Write in simple, everyday, easy-to-read English that any general audience or business owner can understand immediately. "
                    "Avoid heavy corporate jargon, complex vocabulary, or fancy words (avoid words like 'operational complexities', 'synergy', 'paradigm', 'leverage', 'unlock', 'delve', 'elevate', 'supercharge', 'streamline', 'administrative burdens'). Use short sentences and plain, natural words. "
                    "When asked to generate multiple options, make each one genuinely different in angle and opening hook. "
                    "CRITICAL: Do NOT use any markdown formatting. Do NOT use bullet points, hyphens (-), or dashes for lists. Write in short, natural flowing paragraphs. "
                    "STRICT RULE: If generating multiple options, you MUST separate each option strictly with the string '---OPTION---' on a new line. Do NOT output labels like 'Option 1' or 'Variation 2'. "
                    "STRICT RULE: Output ONLY the raw post content. NEVER include conversational filler like 'Here are your posts', 'Sure', or 'You\\'re welcome!'. Start the first post immediately."
                )},
                {"role": "user", "content": prompt}
            ],
            temperature=1.1,
            presence_penalty=1.0,
            frequency_penalty=1.0
        )
        return response.choices[0].message.content
    else:
        # Fallback to standard OpenAI if needed, or raise exception
        raise ValueError("Azure OpenAI configuration is missing or invalid.")

def pick_batch_style_and_typo_indices(count: int, logo_bytes: bytes = None, logo_path: str = None):
    """
    Picks unique background style indices (logo-contrast aware) and unique
    typography format indices for a batch so no two cards in the same batch repeat.
    """
    preferred_bg_tone, _ = analyze_logo_colors(logo_bytes=logo_bytes, logo_path=logo_path)
    eligible_styles = [
        i for i, (_, tone, _) in enumerate(IMAGE_STYLES)
        if preferred_bg_tone == "any" or tone == preferred_bg_tone
    ]
    if len(eligible_styles) >= count:
        style_indices = random.sample(eligible_styles, count)
    else:
        style_indices = [random.choice(eligible_styles) for _ in range(count)]

    all_typos = list(range(len(TYPOGRAPHY_FORMATS)))
    if len(all_typos) >= count:
        typo_indices = random.sample(all_typos, count)
    else:
        typo_indices = [random.choice(all_typos) for _ in range(count)]

    return style_indices, typo_indices

def generate_image_for_post(prompt: str, brand_name: str = None, logo_path: str = None, website_url: str = None, logo_bytes: bytes = None, variation_index: int = 0, preferred_style: str = None, topic: str = None, brand_context: str = None, image_headline: str = None, image_visual: str = None, style_idx: int = None, typo_idx: int = None) -> str:
    from dotenv import load_dotenv
    load_dotenv(override=True)
    
    endpoint_url = os.environ.get("Endpoint")
    api_key = os.environ.get("Secret_Key")
    model_name = os.environ.get("Model", "gpt-image-2.5-flare")
    
    if not endpoint_url or not api_key:
        return None
        
    try:
        # Based on standard AzureOpenAI configuration for images
        client = AzureOpenAI(
            api_key=api_key,
            api_version="2024-02-15-preview",
            azure_endpoint=endpoint_url
        )
        
        preferred_bg_tone, logo_color_guidance = analyze_logo_colors(logo_bytes=logo_bytes, logo_path=logo_path)
        if style_idx is None or not (0 <= style_idx < len(IMAGE_STYLES)):
            eligible_indices = [
                i for i, (_, tone, _) in enumerate(IMAGE_STYLES)
                if preferred_bg_tone == "any" or tone == preferred_bg_tone
            ]
            style_idx = random.choice(eligible_indices)
        _, _, current_style = IMAGE_STYLES[style_idx]
        if typo_idx is None or not (0 <= typo_idx < len(TYPOGRAPHY_FORMATS)):
            typo_idx = random.randrange(len(TYPOGRAPHY_FORMATS))
        _, current_typo_format = TYPOGRAPHY_FORMATS[typo_idx]
        
        # Extract the opening hook from the post so the image headline matches the exact post text
        first_line = next((line.strip() for line in prompt.splitlines() if line.strip()), prompt[:120].strip())
        
        # If user has demonstrated a strong approved style preference, blend in subtle elements of it
        user_preference_guidance = ""
        if preferred_style:
            user_preference_guidance = f"Aesthetic Alignment: {preferred_style}. "
        
        topic_line = f"CHOSEN TOPIC: {topic}\n" if topic else ""
        brand_line = f"BRAND SETUP CONTEXT (product, audience & guidelines): {brand_context[:400]}\n" if brand_context else ""
        logo_line = f"{logo_color_guidance}\n" if logo_color_guidance else ""

        visual_line = f"SPECIFIC VISUAL CONCEPT (non-human, synced to topic & brand): {image_visual}\n" if image_visual else ""
        headline_instruction = (
            f'- MAIN HEADLINE TEXT: Use "{image_headline}" as the main headline. '
            'CRITICAL: You MUST ALSO follow the LAYOUT FORMAT above — if the layout format asks for a sub-headline, eyebrow tag, or supporting tagline, ADD ONE crisp, readable single-line phrase (max 5 to 6 words, never a 3-line paragraph) directly from the POST MESSAGE TO SYNC WITH.\n'
            if image_headline
            else "- CRITICAL: The image text MUST NOT repeat or copy the CAPTION OPENING LINE above. Write fresh, complementary wording tightly synced to the POST MESSAGE TO SYNC WITH.\n"
        )

        image_prompt = (
            "MANDATORY RULE #1 (NON-HUMAN VISUAL ONLY): Strictly ZERO humans, ZERO people, ZERO faces, ZERO hands, ZERO body parts, ZERO silhouettes, and ZERO characters anywhere in the image. "
            "The composition MUST consist EXCLUSIVELY of non-human elements: abstract geometric/glass/light forms, clean brand graphics, architectural surfaces, or minimalist inanimate objects. "
            "NEVER literally depict human actions or emotions mentioned in the text (e.g., never draw people working, surfing, sitting, or resting)—always translate the idea into a sleek, non-human visual metaphor.\n"
            "ART DIRECTION: You are a Senior Creative Director at a top-tier branding agency (Pentagram / Apple / Stripe level). "
            "Design a refined, scroll-stopping, agency-grade social media creative tailored specifically to the CHOSEN TOPIC, BRAND SETUP CONTEXT, and POST MESSAGE below.\n"
            f"{topic_line}"
            f"{brand_line}"
            f"{logo_line}"
            f"{visual_line}"
            f"CAPTION OPENING LINE (DO NOT COPY OR REPEAT THESE EXACT WORDS ON THE IMAGE): {first_line[:180]}\n"
            f"POST MESSAGE TO SYNC WITH: {prompt[:500]}\n"
            f"CREATIVE FORMAT & AESTHETIC: {current_style} {user_preference_guidance}\n"
            f"TYPOGRAPHY & HEADLINE RULES:\n"
            f"- {current_typo_format}\n"
            f"{headline_instruction}"
            "- Use simple, everyday plain English that any general audience understands instantly (no heavy jargon or complex words, no emojis, no bullet lists).\n"
            "- Maintain at least 40% clean negative space. Leave the top-right corner and bottom-left corner 100% EMPTY and BLANK.\n"
            "- STRICTLY FORBIDDEN: Do NOT draw, generate, or include ANY logo, monogram, emblem, icon badge, brand name (e.g., never write 'Naavya AI' or any company name), or website URL anywhere in the image. The real logo is added separately in post-processing.\n"
            "STRICT QUALITY CONSTRAINTS:\n"
            "- Make the visual directly relevant to the CHOSEN TOPIC and BRAND SETUP (e.g., sleek abstract tech, glowing soundwaves, minimal glass/light automation motifs for AI Agents, or clean non-human industry visuals for other domains).\n"
            "- ZERO people/humans/faces/hands/silhouettes. ZERO cluttered desks, sticky notes, stacks of paper, garbled tiny UI text, emojis, or cartoonish illustrations."
        )
        
        try:
            response = client.images.generate(
                model=model_name,
                prompt=image_prompt,
                n=1,
                size="1024x1024"
            )
        except Exception as e:
            # If rejected by safety filter, fallback to a completely neutral generic prompt
            print(f"Initial image generation failed, retrying with safe fallback prompt. Error: {e}")
            try:
                fallback_prompt = (
                    f"Clean aesthetic still-life photography: {current_style}. {user_preference_guidance}"
                    "CRITICAL: Absolutely NO human faces or people. No generic cartoon gradients."
                )
                response = client.images.generate(
                    model=model_name,
                    prompt=fallback_prompt,
                    n=1,
                    size="1024x1024"
                )
            except Exception as e2:
                print(f"Fallback AI generation also failed: {e2}")
                response = None
        
        if response and response.data and len(response.data) > 0:
            img_data = response.data[0]
        else:
            # Guaranteed fallback using Pillow
            img_data = None
            
        # 1. Get raw image bytes
        image_bytes = None
        if img_data:
            if getattr(img_data, 'b64_json', None):
                image_bytes = base64.b64decode(img_data.b64_json)
            elif getattr(img_data, 'url', None):
                resp = requests.get(img_data.url)
                if resp.status_code == 200:
                    image_bytes = resp.content
        
        if not image_bytes:
            # Generate a beautiful gradient fallback image using PIL
            print("Generating fallback gradient image locally...")
            import math
            img = Image.new('RGB', (1024, 1024))
            # Create a simple blue-purple gradient
            for y in range(1024):
                for x in range(1024):
                    r = int(255 * (x / 1024.0) * 0.5)
                    g = int(255 * (y / 1024.0) * 0.3)
                    b = int(255 * (0.5 + 0.5 * (x + y) / 2048.0))
                    img.putpixel((x, y), (r, g, b))
            
            output_io = io.BytesIO()
            img.save(output_io, format="PNG")
            image_bytes = output_io.getvalue()
            
        # 2. Add Watermark and Logo
        try:
            base_img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
            
            # Composite logo if available
            logo_img = None
            if logo_bytes:
                try:
                    logo_img = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
                except Exception as b_err:
                    print(f"Failed to open logo from bytes: {b_err}")
            elif logo_path and os.path.exists(logo_path):
                try:
                    logo_img = Image.open(logo_path).convert("RGBA")
                except Exception as p_err:
                    print(f"Failed to open logo from path: {p_err}")

            if logo_img:
                try:
                    target_width = int(base_img.width * 0.15)
                    aspect_ratio = logo_img.height / logo_img.width
                    target_height = int(target_width * aspect_ratio)
                    logo_img = logo_img.resize((target_width, target_height), Image.Resampling.LANCZOS)
                    
                    padding = 30
                    position = (base_img.width - target_width - padding, padding)

                    # Smart contrast check: if top-right background is too close in brightness to logo,
                    # add a subtle clean rounded pill behind the logo so it always pops sharply
                    try:
                        from PIL import ImageDraw
                        crop_box = (
                            max(0, position[0] - 10),
                            max(0, position[1] - 10),
                            min(base_img.width, position[0] + target_width + 10),
                            min(base_img.height, position[1] + target_height + 10),
                        )
                        bg_pixels = list(base_img.crop(crop_box).resize((24, 24)).getdata())
                        bg_lum = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b, _ in bg_pixels) / len(bg_pixels)
                        logo_pixels = [p for p in logo_img.resize((24, 24)).getdata() if p[3] >= 128]
                        if logo_pixels:
                            logo_lum = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b, _ in logo_pixels) / len(logo_pixels)
                            if abs(bg_lum - logo_lum) < 55:
                                pill_overlay = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
                                pill_draw = ImageDraw.Draw(pill_overlay)
                                pill_fill = (255, 255, 255, 215) if logo_lum < 140 else (15, 20, 30, 200)
                                pill_box = (
                                    position[0] - 12,
                                    position[1] - 8,
                                    position[0] + target_width + 12,
                                    position[1] + target_height + 8,
                                )
                                pill_draw.rounded_rectangle(pill_box, radius=14, fill=pill_fill)
                                base_img = Image.alpha_composite(base_img, pill_overlay)
                    except Exception as contrast_err:
                        print(f"Logo contrast check skipped: {contrast_err}")

                    base_img.alpha_composite(logo_img, dest=position)
                except Exception as comp_err:
                    print(f"Failed to overlay logo: {comp_err}")
            
            # Add jmstech.co at the bottom
            try:
                from PIL import ImageDraw, ImageFont
                draw = ImageDraw.Draw(base_img)
                if not website_url:
                    raise Exception("No website URL provided")
                domain = website_url.replace("https://", "").replace("http://", "").strip("/")
                if not domain.startswith("www."):
                    website_text = "www." + domain
                else:
                    website_text = domain
                font = None
                for font_name in (
                    "arialbd.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                    "DejaVuSans-Bold.ttf",
                ):
                    try:
                        font = ImageFont.truetype(font_name, 38)
                        break
                    except Exception:
                        continue
                if font is None:
                    try:
                        font = ImageFont.load_default(size=38)
                    except TypeError:
                        font = ImageFont.load_default()
                    
                bbox = draw.textbbox((0, 0), website_text, font=font)
                text_w = bbox[2] - bbox[0]
                text_h = bbox[3] - bbox[1]
                
                text_x = 40
                text_y = base_img.height - text_h - 40
                
                # Auto-detect bottom-left background brightness so website URL is crisp on both light & dark images
                url_crop = (
                    max(0, text_x - 8),
                    max(0, text_y - 8),
                    min(base_img.width, text_x + text_w + 8),
                    min(base_img.height, text_y + text_h + 8),
                )
                url_bg_pixels = list(base_img.crop(url_crop).resize((24, 12)).getdata())
                url_bg_lum = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b, _ in url_bg_pixels) / len(url_bg_pixels)

                if url_bg_lum > 140:
                    text_fill = (20, 24, 35, 245)
                    shadow_fill = (255, 255, 255, 160)
                else:
                    text_fill = (255, 255, 255, 255)
                    shadow_fill = (0, 0, 0, 180)

                # Draw text with subtle drop shadow for readability
                shadow_offset = 2
                draw.text((text_x + shadow_offset, text_y + shadow_offset), website_text, font=font, fill=shadow_fill)
                draw.text((text_x, text_y), website_text, font=font, fill=text_fill)
            except Exception as txt_err:
                print(f"Failed to draw website text: {txt_err}")
                
            output_io = io.BytesIO()
            base_img.save(output_io, format="PNG")
            image_bytes = output_io.getvalue()
        except Exception as e:
            print(f"Image modification failed: {e}")
            
        # 3. Save the image to the storage (Azure Blob or local filesystem)
        filename = f"ai_images/generated_img_s{style_idx}_{uuid.uuid4().hex[:8]}.png"
        saved_path = default_storage.save(filename, ContentFile(image_bytes))
            
        # 4. Return the URL to access it
        return default_storage.url(saved_path)
    except Exception as e:
        print(f"Image generation failed: {e}")
        
    return None


def generate_content_with_gemini(prompt: str) -> str:
   
    from dotenv import load_dotenv
    import os
    import requests
    load_dotenv(override=True)
    api_key = os.environ.get("gemini_key")
    if not api_key:
        raise ValueError("Gemini API key (gemini_key) is missing in .env")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-pro:generateContent?key={api_key}"
    headers = {'Content-Type': 'application/json'}
    payload = {
        "system_instruction": {
            "parts": {
                # "text": "You are a top-tier expert social media manager. Write highly engaging, human-like social media posts."
                "text": (
                    "You are a top-tier Direct-Response Copywriter and Social Media Operations Director. "
                    "Write highly engaging, human-like social media posts that convert, drive engagement, and are engineered for social media feeds. "
                    "Use pattern-interrupt hooks (e.g., 3-second curiosity-gap headlines) and clear transition lines. "
                    "Maximize save-to-reach potential by delivering high-density value breakdowns."
                )
            }
        },
        "contents": [{"parts": [{"text": prompt}]}]
    }
    
    import time
    for attempt in range(3):
        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            return data['candidates'][0]['content']['parts'][0]['text']
        except requests.exceptions.HTTPError as e:
            if response.status_code in (429, 503) and attempt < 2:
                print(f"Retrying text generation due to {response.status_code}...")
                time.sleep(2 ** attempt)
                continue
            print(f"Error calling Gemini API for text: {e}")
            raise ValueError(f"Gemini API text generation failed: {e}")
        except Exception as e:
            print(f"Error calling Gemini API for text: {e}")
            raise ValueError(f"Gemini API text generation failed: {e}")


def generate_image_with_gemini(prompt: str, brand_name: str = None, logo_path: str = None) -> str:
    # Separate function to generate an image using Gemini's API (e.g. Imagen 3 if available on the key).
    from dotenv import load_dotenv
    import os
    import requests
    load_dotenv(override=True)
    api_key = os.environ.get("gemini_key")
    if not api_key:
        return None

    url = f"https://generativelanguage.googleapis.com/v1beta/models/nano-banana-pro-preview:generateContent?key={api_key}"
    headers = {'Content-Type': 'application/json'}
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ]
    }
    
    import time
    for attempt in range(3):
        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            
            if 'candidates' in data and len(data['candidates']) > 0:
                parts = data['candidates'][0].get('content', {}).get('parts', [])
                if parts and 'inlineData' in parts[0]:
                    b64_img = parts[0]['inlineData'].get('data')
                    if b64_img:
                        import base64
                        import uuid
                        from django.conf import settings
                        
                        image_bytes = base64.b64decode(b64_img)
                        
                        # We can add logo compositing here if needed, similar to old code
                        
                        filename = f"ai_images/gemini_img_{uuid.uuid4().hex[:8]}.png"
                        saved_path = default_storage.save(filename, ContentFile(image_bytes))
                        return default_storage.url(saved_path)
            return None
        except requests.exceptions.HTTPError as e:
            if response.status_code in (429, 503) and attempt < 2:
                if hasattr(response, 'text') and 'quota' in response.text.lower():
                    break
                time.sleep(5)
                continue
            print(f"Error calling Gemini Image API: {e}")
            return "https://placehold.co/800x800/png?text=Fallback+Image+(Quota+Exceeded)"
        except Exception as e:
            print(f"Error calling Gemini Image API: {e}")
            return "https://placehold.co/800x800/png?text=Fallback+Image+(Quota+Exceeded)"
            
    return "https://placehold.co/800x800/png?text=Fallback+Image+(Quota+Exceeded)"


def generate_video_with_gemini(prompt: str) -> str:
    # Separate function to generate a video using Gemini's API.
    from dotenv import load_dotenv
    import os
    load_dotenv(override=True)
    api_key = os.environ.get("gemini_key")
    if not api_key:
        return None

    url = f"https://generativelanguage.googleapis.com/v1beta/models/veo-3.1-fast-generate-preview:predictLongRunning?key={api_key}"
    headers = {'Content-Type': 'application/json'}
    payload = {
        "instances": [
            {"prompt": prompt}
        ],
        "parameters": {
            "sampleCount": 1
        }
    }
    
    import time
    for attempt in range(3):
        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            
            if 'candidates' in data and len(data['candidates']) > 0:
                parts = data['candidates'][0].get('content', {}).get('parts', [])
                if parts and 'inlineData' in parts[0]:
                    b64_video = parts[0]['inlineData'].get('data')
                    if b64_video:
                        import base64
                        import uuid
                        
                        video_bytes = base64.b64decode(b64_video)
                        filename = f"ai_videos/gemini_video_{uuid.uuid4().hex[:8]}.mp4"
                        saved_path = default_storage.save(filename, ContentFile(video_bytes))
                        return default_storage.url(saved_path)
            return None
        except requests.exceptions.HTTPError as e:
            if response.status_code in (429, 503) and attempt < 2:
                if hasattr(response, 'text') and 'quota' in response.text.lower():
                    break
                time.sleep(5)
                continue
            print(f"Error calling Gemini Video API: {e} - Response: {response.text}")
            return None
        except Exception as e:
            print(f"Error calling Gemini Video API: {e}")
            return None
            
    return None
