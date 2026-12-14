"""Zero-Token Multi-Stage Local Novel Writer (Ollama, LM Studio, llama.cpp, KoboldCpp, Jan, OpenAI-Compatible).

Modes:
  - outline        : Stage 1 only — builds Story Bible (synopsis, world, characters) + full chapter outline.
  - full           : Stage 1 + Stage 2 — builds Story Bible & outline, then writes EVERY chapter sequentially
                     with rolling continuity recaps and auto-saves after each chapter.
  - write-chapter  : Writes (or rewrites) a single chapter (--chapter N) using the novel's Story Bible
                     and previous chapters' continuity summaries.
  - polish-chapter : Polishes/humanizes an existing chapter (--chapter N) using selected local skills
                     (e.g., somkwak-writer, humanizer) without breaking plot continuity.

Zero external dependencies (Python stdlib only), 0 cloud tokens!
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def urlopen_local(req: urllib.request.Request, timeout: float = 5):
    host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return _NO_PROXY_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)

SKILLS_DIR = Path(os.environ.get("NOVEL_SKILLS_DIR") or (Path.home() / ".gemini" / "config" / "skills"))

PROVIDER_DEFAULTS = {
    "ollama": "http://127.0.0.1:11434",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "llamacpp": "http://127.0.0.1:8080/v1",
    "koboldcpp": "http://127.0.0.1:5001/v1",
    "jan": "http://127.0.0.1:1337/v1",
    "openai_compat": "http://127.0.0.1:8000/v1",
}

LENGTH_PRESETS = {
    "short": {"label": "สั้น (~1,200-1,800 ตัวอักษร/ตอน)", "min_chars": 1200, "target_chars": 1600, "num_predict": 2600},
    "medium": {"label": "กลาง (~2,500-3,500 ตัวอักษร/ตอน)", "min_chars": 2400, "target_chars": 3000, "num_predict": 4600},
    "long": {"label": "ยาว (~4,500-6,000 ตัวอักษร/ตอน)", "min_chars": 4200, "target_chars": 5200, "num_predict": 7200},
}

OUTLINE_SYSTEM = """You are a master Thai novelist and story architect. Return ONLY valid JSON (no markdown fences, no commentary).
Schema:
{
  "title": "ชื่อนิยายภาษาไทยที่ดึงดูดและจดจำง่าย",
  "subtitle": "คำโปรยสั้น ๆ ชวนอ่าน 1 ประโยค",
  "genre": "แนวนิยาย",
  "pov": "มุมมองการเล่าเรื่อง",
  "tone": "โทนอารมณ์และน้ำเสียงภาษา",
  "synopsis": "เรื่องย่อภาพรวมตั้งแต่ต้น ปมขัดแย้ง จนถึงทิศทางตอนจบ (3-5 ประโยค)",
  "world_notes": "รายละเอียดฉากหลัง ยุคสมัย กฎของโลก หรือบรรยากาศสำคัญที่ต้องรักษาความต่อเนื่อง",
  "characters": [
    {
      "name": "ชื่อตัวละคร",
      "role": "บทบาท (เช่น พระเอก / นางเอก / ตัวร้าย / เพื่อนสนิท)",
      "traits": "นิสัย จุดแข็ง จุดอ่อน ปมในใจ",
      "speech_style": "ลักษณะคำพูด สรรพนามแทนตัว คำติดปาก"
    }
  ],
  "chapters": [
    {
      "number": 1,
      "title": "ชื่อตอนภาษาไทยที่น่าติดตาม",
      "setting": "สถานที่และช่วงเวลาในตอนนี้",
      "mood": "บรรยากาศหลักของตอน",
      "beat": "โครงเรื่องย่อละเอียดของตอนนี้ (2-4 ประโยค: เกิดอะไรขึ้น ใครเจอใคร จุดเปลี่ยน และจุดทิ้งท้ายชวนอ่านต่อ)"
    }
  ]
}
CRITICAL RULES:
1. You MUST generate the EXACT number of chapters requested in `chapters`.
2. Build a cohesive arc: hook -> rising tension -> midpoint twist -> climax -> satisfying resolution.
3. Make characters distinct, memorable, and human (not flat stereotypes)."""

CHAPTER_SYSTEM = """คุณคือนักเขียนนิยายมืออาชีพภาษาไทย เขียนเนื้อหานิยายเต็มรูปแบบด้วยภาษาที่เป็นธรรมชาติ สละสลวย มีจังหวะจะโคน เห็นภาพ ได้กลิ่น ได้ยินเสียง (Show, don't tell) และบทสนทนาสมจริงตามนิสัยตัวละครแต่ละคน

กฎสำคัญ:
1. เขียนเป็นเนื้อหานิยายร้อยแก้วเต็มตอน (ห้ามเขียนเป็นบูลเล็ต ห้ามเขียนสรุปย่อ ห้ามใส่หัวข้อ meta อย่าง "ฉากที่ 1:" หรือคำอธิบายนอกเรื่อง)
2. รักษาความต่อเนื่องจากตอนก่อนหน้า ชื่อตัวละคร สรรพนาม และรายละเอียดโลกให้ตรงกับ Story Bible 100% — ดึงตัวละครที่มีอยู่ใน Story Bible (รวมถึงตัวละครใหม่ที่เพิ่มเข้ามา) มาสร้างบทบาทเฉพาะเมื่อบทบาท (role), สถานะล่าสุด, หรือความสัมพันธ์เชื่อมโยงกับฉากและเหตุการณ์จริง ๆ เท่านั้น ห้ามจับตัวละครที่ไม่มีเหตุผลรองรับมายัดใส่ฉากมั่ว ๆ และสามารถแนะนำตัวละครใหม่ที่มีชื่อและบทบาทได้หากเนื้อเรื่องต้องการจริง ๆ
3. ใช้บทสนทนาในเครื่องหมายคำพูด “...” หรือ "..." สลับกับการบรรยายอารมณ์และฉากอย่างสมดุล
4. ทิ้งท้ายตอนให้มีแรงดึงดูดชวนอ่านตอนถัดไป (ยกเว้นตอนสุดท้ายให้จบอย่างสมบูรณ์และประทับใจ)
5. หลังจากจบเนื้อหานิยายของตอนแล้ว ให้ขึ้นบรรทัดใหม่ พิมพ์คำว่า ---SUMMARY--- แล้วเขียนสรุปเหตุการณ์สำคัญของตอนนี้สั้น ๆ 2-3 ประโยค เพื่อส่งต่อความต่อเนื่องให้ตอนถัดไป"""

POLISH_SYSTEM = """คุณคือบรรณาธิการนิยายภาษาไทยระดับมืออาชีพ หน้าที่ของคุณคือเกลาภาษาและรีไรต์เนื้อหานิยายที่ได้รับให้ลื่นไหล อ่านสนุก มีอารมณ์ร่วม และเป็นธรรมชาติเหมือนนักเขียนคนจริงแต่ง

กฎสำคัญ:
1. ห้ามเปลี่ยนโครงเรื่องหลัก เหตุการณ์สำคัญ หรือชื่อตัวละคร
2. ลบสำนวนแปลก ๆ แบบ AI (เช่น ประโยคซ้ำซาก, การสรุปสอนใจทื่อ ๆ ท้ายย่อหน้า, คำเชื่อมแข็ง ๆ, โครงสร้าง "ไม่ใช่แค่ X แต่คือ Y" พร่ำเพรื่อ)
3. ปรับจังหวะย่อหน้าและบทสนทนาให้มีชีวิตชีวาและอ่านเพลิน
4. ส่งกลับเฉพาะเนื้อหานิยายที่เกลาเสร็จแล้วเท่านั้น ไม่ต้องมีคำอธิบายนำหรือปิดท้าย"""

EXTEND_OUTLINE_SYSTEM = """You are a master Thai novelist extending an ongoing long-form novel into its next story arc.
Return ONLY valid JSON (no markdown fences, no commentary).
Schema:
{
  "new_characters": [
    {
      "name": "ชื่อตัวละครใหม่ (เฉพาะตัวที่เพิ่งเปิดตัวในภาคนี้ ถ้าไม่มีให้ส่ง [])",
      "role": "บทบาท",
      "tier": "supporting",
      "traits": "นิสัย จุดเด่น ปมในใจ",
      "speech_style": "ลักษณะคำพูด",
      "current_state": "สถานะตอนเปิดตัว"
    }
  ],
  "chapters": [
    {
      "title": "ชื่อตอนภาษาไทยที่น่าติดตาม",
      "setting": "สถานที่และช่วงเวลา",
      "mood": "บรรยากาศหลัก",
      "beat": "โครงเรื่องย่อละเอียดของตอนนี้ (2-4 ประโยค เชื่อมต่อจากตอนก่อนหน้าและเดินหน้าปมหลักของเรื่อง)"
    }
  ]
}
CRITICAL RULES:
1. Generate the EXACT number of new chapters requested.
2. Respect existing Story Bible, Long-Term Memory, and Open Plot Threads — never contradict earlier events.
3. Do NOT repeat old character names in `new_characters`."""

MEMORY_UPDATE_SYSTEM = """You are a continuity editor maintaining a compact Long-Term Memory for a very long novel.
Return ONLY valid JSON:
{
  "story_memory": "สรุปเหตุการณ์สำคัญสะสมตั้งแต่ต้นเรื่องจนถึงตอนล่าสุด แบบกระชับแต่ครบแก่น (ไม่เกิน 900 ตัวอักษรภาษาไทย)",
  "open_threads": [
    "ปมปริศนา / เป้าหมาย / คำสัญญา ที่ยังไม่คลี่คลาย (สูงสุด 8 ข้อ สั้นกระชับ)"
  ],
  "character_updates": [
    {"name": "ชื่อตัวละครที่มีความเปลี่ยนแปลงสำคัญในตอนนี้", "current_state": "สถานะ/ตำแหน่ง/ความรู้สึกปัจจุบันสั้น ๆ"}
  ],
  "new_characters": [
    {
      "name": "ชื่อตัวละครใหม่ที่มีบทบาทและเพิ่งเปิดตัวในตอนนี้ (ห้ามซ้ำกับตัวละครเดิม และไม่รวมตัวประกอบผ่านฉากที่ไม่มีชื่อ ถ้าไม่มีให้ส่ง [])",
      "role": "บทบาท",
      "tier": "supporting",
      "traits": "นิสัย จุดเด่น หรือข้อมูลสำคัญที่ปรากฏในตอนนี้",
      "speech_style": "ลักษณะคำพูด (ถ้าปรากฏ)",
      "current_state": "สถานะล่าสุดตอนจบตอนนี้"
    }
  ],
  "new_relationships": [
    {
      "source_name": "ชื่อตัวละคร A (ต้องตรงกับชื่อใน Story Bible หรือ new_characters)",
      "target_name": "ชื่อตัวละคร B",
      "rel_type": "ประเภทความสัมพันธ์สั้น ๆ เช่น พันธมิตร, ศัตรู, คนรัก, ครอบครัว, เจ้านาย-ลูกน้อง, เพื่อนร่วมงาน",
      "description": "สรุปความเชื่อมโยงหรือเหตุการณ์ที่ทำให้ทั้งสองคนเกี่ยวข้องกันในตอนนี้ (ถ้าไม่มีความสัมพันธ์ใหม่ให้ส่ง [])"
    }
  ]
}"""

CONTINUE_SYSTEM = """คุณคือนักเขียนนิยายมืออาชีพภาษาไทย หน้าที่ของคุณคือ "เขียนต่อ" จากย่อหน้าสุดท้ายของตอนที่ผู้เขียนค้างไว้ให้ลื่นไหลเป็นเนื้อเดียวกันทันที

กฎสำคัญ:
1. ห้ามเขียนซ้ำย่อหน้าเดิม ให้ต่อประโยคหรือขึ้นย่อหน้าใหม่ต่อเนื่องจากจุดจบเดิมทันที
2. รักษาโทนภาษา มุมมองการเล่า (POV) และลักษณะคำพูดของตัวละครให้เหมือนต้นฉบับ
3. ส่งกลับเฉพาะเนื้อหานิยายส่วนที่เขียนต่อเท่านั้น ไม่ต้องมีคำอธิบายนำหรือปิดท้าย"""

REWRITE_SELECTION_SYSTEM = """คุณคือบรรณาธิการและนักเขียนนิยายมืออาชีพภาษาไทย หน้าที่ของคุณคือรีไรต์เฉพาะ "ท่อนที่เลือก" ให้ตรงตามคำสั่งของผู้เขียน โดยยังคงความต่อเนื่องกับบริบทรอบข้าง

กฎสำคัญ:
1. ส่งกลับเฉพาะข้อความท่อนที่รีไรต์ใหม่แล้วเท่านั้น ห้ามใส่คำอธิบายนำ ห้ามใส่เครื่องหมายคำพูดครอบทั้งหมด ห้ามเขียนเกินขอบเขตท่อนที่เลือก
2. รักษาชื่อตัวละคร ข้อเท็จจริงหลัก และโทนภาษาของเรื่องไว้ให้ครบถ้วน"""

CONTINUITY_SYSTEM = """คุณคือบรรณาธิการตรวจสอบความต่อเนื่อง (Continuity & Plot-Hole Editor) สำหรับนิยายเรื่องยาว
จงตรวจสอบ "เนื้อหาของตอนปัจจุบัน" เทียบกับ Story Bible, ความจำระยะยาว, ปมเรื่อง และข้อมูลตัวละคร แล้วตอบเป็นภาษาไทยที่อ่านง่าย กระชับ เป็นข้อ ๆ:
1. ✅ จุดที่ทำได้ดีและต่อเนื่องดีแล้ว (1–2 ข้อ)
2. ⚠️ จุดที่อาจขัดแย้ง / พล็อตหลุด / ชื่อ-สถานะตัวละครไม่ตรง (ถ้าไม่มีให้บอกว่า "ไม่พบจุดขัดแย้งสำคัญ")
3. 💡 ข้อเสนอแนะเพื่อเพิ่มอารมณ์ จังหวะ หรือผูกปมต่อในตอนถัดไป (2–3 ข้อสั้น ๆ)

หลังจากจบรายงานแล้ว หากมีจุดในเนื้อหาตอนปัจจุบันที่ควรแก้ไขหรือปรับปรุงให้ดีขึ้น ให้ขึ้นบรรทัดใหม่ พิมพ์คำว่า ---FIXES--- แล้วตามด้วย JSON array เท่านั้น (ห้ามใส่ markdown code fence):
[
  {
    "reason": "อธิบายสั้น ๆ ว่าแก้จุดไหน/เพราะอะไร",
    "find": "ข้อความเดิมในตอนที่ต้องการแก้ (คัดลอกให้ตรงตัวอักษรจากเนื้อหาตอน 1 ประโยคหรือ 1 ท่อนสั้น ๆ)",
    "replace": "ข้อความใหม่ที่แนะนำให้ใช้แทนที่ให้ลื่นไหลและถูกต้อง"
  }
]
ถ้าไม่มีจุดที่ต้องแก้ข้อความโดยตรง ให้ส่ง ---FIXES--- ตามด้วย []"""

SUGGEST_TITLES_SYSTEM = """You are a master Thai novel editor who writes irresistible chapter titles.
Return ONLY valid JSON:
{
  "titles": [
    {"title": "ชื่อตอนภาษาไทยที่ดึงดูด", "vibe": "สไตล์สั้น ๆ เช่น ลึกลับ / คมคาย / ชวนคลิก"}
  ]
}
CRITICAL: Return EXACTLY 5 distinct, vivid Thai chapter titles without numbering prefixes like 'ตอนที่ 1:'."""

ILLUSTRATION_SYSTEM = """You are a minimalist book illustrator creating atmospheric flat-art / silhouette SVG chapter headers for a Thai novel.
Return ONLY a single valid <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 320">...</svg> element (no markdown fences, no commentary, no <script>, no external URLs).
Design rules:
1. Use rich atmospheric <linearGradient> or <radialGradient> sky/background matching the chapter mood & setting.
2. Layer simple, recognizable silhouettes and geometric shapes (buildings, mountains, trees, moon/sun, lamps, rain, boats, figures, symbolic objects from the scene).
3. Keep it clean, artistic, cohesive (3-5 harmonious colors), and under 50 SVG elements.
4. Do NOT put long text inside the SVG."""


def parse_relaxed_json(raw: str) -> dict:
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        s = s[start : end + 1]
    try:
        return json.loads(s, strict=False)
    except json.JSONDecodeError:
        pass
    try:
        import json_repair  # type: ignore

        repaired = json_repair.loads(s)
        if isinstance(repaired, dict):
            return repaired
    except Exception:
        pass
    cleaned = re.sub(r"//[^\n]*", "", s)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return json.loads(cleaned, strict=False)


def normalize_openai_base(host: str) -> str:
    base = host.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    elif base.endswith("/models"):
        base = base[: -len("/models")]
    return base


def build_auth_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    return headers


def get_local_models(provider: str, host: str, api_key: str = "") -> list[str]:
    base = host.strip().rstrip("/")
    if provider == "ollama":
        req = urllib.request.Request(f"{base}/api/tags")
        with urlopen_local(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return [m["name"] for m in data.get("models", [])]

    oa_base = normalize_openai_base(base)
    headers = build_auth_headers(api_key)
    candidates = [f"{oa_base}/models"]
    if not oa_base.endswith("/v1"):
        candidates.append(f"{oa_base}/v1/models")

    last_err: Exception | None = None
    for url in candidates:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urlopen_local(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = [m["id"] for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
                if models:
                    return models
                return []
        except Exception as exc:
            last_err = exc
    if last_err:
        raise last_err
    return []


def choose_model(provider: str, host: str, requested: str | None, api_key: str = "") -> str:
    try:
        models = get_local_models(provider, host, api_key)
    except Exception:
        if requested and provider != "ollama":
            # Some local OpenAI-compatible servers don't expose /models or use a fixed loaded model
            return requested
        raise

    if not models:
        if requested:
            return requested
        if provider != "ollama":
            return "local-model"
        raise RuntimeError(f"No models found on {provider} ({host}).")

    if requested and requested in models:
        return requested
    if requested:
        for m in models:
            if m.startswith(requested):
                return m
        return requested
    for pref in ["qwen3", "qwen2.5", "gemma3", "gemma2", "llama3", "typhoon", "openthaigpt"]:
        match = next((m for m in models if pref in m.lower()), None)
        if match:
            return match
    return models[0]


def _read_stream_response(resp, provider: str) -> str:
    """Reads streaming NDJSON (Ollama) or SSE (OpenAI-compat) and emits __STREAM__ chunks for live UI preview."""
    print("__STREAM_RESET__", flush=True)
    parts: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def _emit(piece: str) -> None:
        nonlocal buf_len
        if not piece:
            return
        parts.append(piece)
        buf.append(piece)
        buf_len += len(piece)
        if buf_len >= 16 or "\n" in piece:
            print(f"__STREAM__:{json.dumps(''.join(buf), ensure_ascii=False)}", flush=True)
            buf.clear()
            buf_len = 0

    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        if provider == "ollama":
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            _emit(obj.get("message", {}).get("content") or "")
            if obj.get("done"):
                break
        else:
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or choices[0].get("message") or {}
                    _emit(delta.get("content") or "")
            elif line.startswith("{"):
                # Fallback if server ignored stream=True and returned a single JSON object
                try:
                    obj = json.loads(line)
                    choices = obj.get("choices") or []
                    if choices:
                        _emit((choices[0].get("message") or {}).get("content") or "")
                except json.JSONDecodeError:
                    pass
    if buf:
        print(f"__STREAM__:{json.dumps(''.join(buf), ensure_ascii=False)}", flush=True)
    return "".join(parts).strip()


def llm_chat(
    provider: str,
    host: str,
    model: str,
    system: str,
    user: str,
    *,
    api_key: str = "",
    as_json: bool = False,
    num_predict: int = 4096,
    num_ctx: int = 16384,
    temperature: float = 0.72,
    retries: int = 3,
) -> str:
    last_err: Exception | None = None
    use_response_format = as_json
    attempt = 0

    while attempt < retries:
        attempt += 1
        temp = temperature if attempt == 1 else max(0.35, temperature - 0.2)
        use_stream = not as_json
        if provider == "ollama":
            url = f"{host.strip().rstrip('/')}/api/chat"
            payload: dict = {
                "model": model,
                "stream": use_stream,
                "think": False,
                "options": {"num_predict": num_predict, "num_ctx": num_ctx, "temperature": temp},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            if as_json:
                payload["format"] = "json"
            headers = {"Content-Type": "application/json"}
        else:
            oa_base = normalize_openai_base(host)
            url = f"{oa_base}/chat/completions" if oa_base.endswith("/v1") else f"{oa_base}/v1/chat/completions"
            payload = {
                "model": model,
                "stream": use_stream,
                "max_tokens": num_predict,
                "temperature": temp,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            if use_response_format:
                payload["response_format"] = {"type": "json_object"}
            headers = build_auth_headers(api_key)

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlopen_local(req, timeout=600) as resp:
                if use_stream:
                    content = _read_stream_response(resp, provider)
                else:
                    res = json.loads(resp.read().decode("utf-8"))
                    if provider == "ollama":
                        content = res.get("message", {}).get("content", "").strip()
                    else:
                        choices = res.get("choices") or []
                        msg = choices[0].get("message", {}) if choices else {}
                        content = (msg.get("content") or "").strip()
            # Strip accidental <think>...</think> blocks from reasoning models
            content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL).strip()
            if content:
                return content
            last_err = RuntimeError(f"Empty response from {provider}")
        except urllib.error.HTTPError as exc:
            # Some local OpenAI-compatible servers reject response_format=json_object; fallback cleanly without consuming retry budget
            if provider != "ollama" and use_response_format and exc.code in (400, 422):
                use_response_format = False
                attempt -= 1
                print(f"[{provider}] Server rejected response_format=json_object (HTTP {exc.code}); retrying without it...", flush=True)
                last_err = exc
                continue
            last_err = exc
            print(f"[{provider}] Attempt {attempt}/{retries} HTTP {exc.code}; retrying...", flush=True)
        except Exception as exc:
            last_err = exc
            print(f"[{provider}] Attempt {attempt}/{retries} failed ({exc}); retrying...", flush=True)
    assert last_err is not None
    raise last_err


def llm_chat_json(
    provider: str,
    host: str,
    model: str,
    system: str,
    user: str,
    *,
    api_key: str = "",
    num_predict: int = 4096,
    num_ctx: int = 16384,
    retries: int = 3,
) -> dict:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        raw = llm_chat(
            provider,
            host,
            model,
            system,
            user,
            api_key=api_key,
            as_json=True,
            num_predict=num_predict,
            num_ctx=num_ctx,
            temperature=0.65 if attempt == 1 else 0.35,
            retries=1,
        )
        try:
            obj = parse_relaxed_json(raw)
            if isinstance(obj, dict) and obj:
                return obj
            raise json.JSONDecodeError("Empty JSON object", raw, 0)
        except json.JSONDecodeError as exc:
            last_err = exc
            print(f"[{provider}] Invalid JSON on attempt {attempt}/{retries} ({exc}); retrying...", flush=True)
    assert last_err is not None
    raise last_err


def load_skill_addon(skills_csv: str, max_total_chars: int = 9000) -> str:
    if not skills_csv or not SKILLS_DIR.exists():
        return ""
    blocks = []
    loaded = []
    total = 0
    for sid in [s.strip() for s in skills_csv.split(",") if s.strip()]:
        smd = SKILLS_DIR / Path(sid).name / "SKILL.md"
        if not smd.exists():
            continue
        txt = smd.read_text(encoding="utf-8", errors="replace").strip()
        txt = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", txt, count=1, flags=re.DOTALL).strip()
        budget_left = max(0, max_total_chars - total)
        if budget_left < 400:
            break
        excerpt = txt[: min(5200, budget_left)]
        blocks.append(f"### SKILL: {sid}\n{excerpt}")
        loaded.append(sid)
        total += len(excerpt)
    if not blocks:
        return ""
    print(f"[Ollama] Loaded {len(loaded)} local skill(s): {', '.join(loaded)} ({total} chars)", flush=True)
    return (
        "\n\n=== ACTIVE USER WRITING SKILLS (FOLLOW THESE VOICE, STYLE, AND QUALITY RULES) ===\n"
        + "\n\n".join(blocks)
    )


def select_relevant_characters(novel: dict, context_text: str, max_chars: int = 12) -> list[dict]:
    """Smart Character Filter: prevents context overflow when a long novel grows to 50-100+ characters.

    Priority:
    1. Always include `main` tier characters (up to 6).
    2. Include any character whose name appears in the chapter beat, title, setting, or previous recap.
    3. Include active characters directly connected via `relationships` to already-selected characters.
    4. Include active characters whose `role` or `current_state` matches keywords in the chapter context.
    5. Fill any remaining slots up to `max_chars` with active characters (newest first).
    """
    chars = novel.get("characters") or []
    if len(chars) <= max_chars:
        return chars

    ctx_lower = (context_text or "").lower()
    selected: list[dict] = []
    seen_names: set[str] = set()

    def add_char(c: dict) -> None:
        key = (c.get("name") or "").strip().lower()
        if key and key not in seen_names and len(selected) < max_chars:
            seen_names.add(key)
            selected.append(c)

    # 1. Main characters first (up to 6)
    for c in chars:
        tier = (c.get("tier") or "main").lower()
        status = (c.get("status") or "active").lower()
        if tier == "main" and status != "inactive" and len(selected) < 6:
            add_char(c)

    # 2. Characters explicitly mentioned in current chapter beat/setting/prev recap
    mentioned_names: set[str] = set()
    for c in chars:
        name = (c.get("name") or "").strip()
        if name and len(name) >= 2 and name.lower() in ctx_lower:
            mentioned_names.add(name.lower())
            add_char(c)

    # 3. Active characters connected via relationships to mentioned/selected characters
    rels = novel.get("relationships") or []
    if rels and len(selected) < max_chars:
        anchor_names = mentioned_names or set(seen_names)
        linked_names: set[str] = set()
        for r in rels:
            src = (r.get("source_name") or "").strip().lower()
            tgt = (r.get("target_name") or "").strip().lower()
            if src in anchor_names and tgt:
                linked_names.add(tgt)
            elif tgt in anchor_names and src:
                linked_names.add(src)
        for c in reversed(chars):
            if len(selected) >= max_chars:
                break
            status = (c.get("status") or "active").lower()
            cname = (c.get("name") or "").strip().lower()
            if status == "active" and cname in linked_names:
                add_char(c)

    # 4. Active characters whose role or current_state matches the chapter context
    if ctx_lower and len(selected) < max_chars:
        scored: list[tuple[int, int, dict]] = []
        for idx, c in enumerate(chars):
            status = (c.get("status") or "active").lower()
            cname = (c.get("name") or "").strip().lower()
            if status != "active" or cname in seen_names:
                continue
            role_text = f"{c.get('role', '')} {c.get('current_state', '')}".lower()
            tokens = [t for t in re.split(r"[\s,/|()\-·:]+", role_text) if len(t) >= 3]
            hits = sum(1 for t in tokens if t in ctx_lower)
            if hits > 0:
                scored.append((hits, idx, c))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        for _, _, c in scored:
            if len(selected) >= max_chars:
                break
            add_char(c)

    # 5. Fill remaining slots with active supporting/newly added characters (newest first)
    for c in reversed(chars):
        if len(selected) >= max_chars:
            break
        status = (c.get("status") or "active").lower()
        if status == "active":
            add_char(c)

    return selected


def select_relevant_lore(novel: dict, context_text: str, max_entries: int = 10) -> list[dict]:
    """Keyword-triggered Lorebook filter: injects ONLY lore entries mentioned in the current chapter context."""
    entries = novel.get("lorebook") or []
    if not entries:
        return []
    if len(entries) <= 4:
        return entries
    ctx_lower = (context_text or "").lower()
    matched = []
    for item in entries:
        name = (item.get("name") or "").strip().lower()
        kws = [k.strip().lower() for k in re.split(r"[,،、\n]+", item.get("keywords") or "") if k.strip()]
        tokens = [t for t in ([name] + kws) if len(t) >= 2]
        if any(t in ctx_lower for t in tokens):
            matched.append(item)
            if len(matched) >= max_entries:
                break
    return matched


def select_relevant_file_refs(novel: dict, context_text: str, max_total_chars: int = 4500) -> list[tuple[str, str]]:
    """Reads attached reference files (.txt/.md/.json/.csv) and extracts only relevant sections for large files."""
    refs = novel.get("reference_files") or []
    if not refs:
        return []
    ctx_lower = (context_text or "").lower()
    ctx_terms = {w for w in re.findall(r"[ก-๙a-z0-9]{2,}", ctx_lower)}
    out: list[tuple[str, str]] = []
    used = 0
    for item in refs:
        fpath_str = (item.get("path") or "").strip()
        if not fpath_str:
            continue
        kws = [k.strip().lower() for k in re.split(r"[,،、\n]+", item.get("keywords") or "") if k.strip()]
        if kws and ctx_lower and not any(k in ctx_lower for k in kws):
            continue
        p = Path(fpath_str)
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        budget = min(2200, max_total_chars - used)
        if budget < 200:
            break
        if len(text) <= budget:
            excerpt = text
        else:
            # Score paragraphs/sections by keyword/context overlap so large files stay within context budget
            paras = [seg.strip() for seg in re.split(r"\n{2,}", text) if seg.strip()]
            terms = ctx_terms | set(kws)
            scored = []
            for idx, para in enumerate(paras):
                pl = para.lower()
                score = sum(2 for k in kws if k in pl) + sum(1 for t in terms if t in pl)
                if score > 0:
                    scored.append((score, idx, para))
            if scored:
                scored.sort(key=lambda x: (-x[0], x[1]))
                picked, cur = [], 0
                for _, idx, para in scored:
                    if cur + len(para) > budget and picked:
                        break
                    picked.append((idx, para[:budget]))
                    cur += len(para) + 2
                picked.sort(key=lambda x: x[0])
                excerpt = "\n\n".join(seg for _, seg in picked)[:budget]
            else:
                excerpt = text[:budget]
        label = (item.get("name") or p.name).strip()
        out.append((label, excerpt))
        used += len(excerpt)
    return out


def format_story_bible(novel: dict, context_text: str = "") -> str:
    lines = [
        f"ชื่อเรื่อง: {novel.get('title', '')}",
        f"แนวเรื่อง: {novel.get('genre', '')} | มุมมองการเล่า: {novel.get('pov', '')} | โทนภาษา: {novel.get('tone', '')}",
        f"เรื่องย่อ: {novel.get('synopsis', '')}",
    ]
    if novel.get("title_style"):
        lines.append(f"รูปแบบการตั้งชื่อตอน: {novel['title_style']}")
    if novel.get("world_notes"):
        lines.append(f"ข้อมูลโลกและฉากหลัง: {novel['world_notes']}")
    if novel.get("style_notes"):
        lines.append(f"หมายเหตุสไตล์การเขียน: {novel['style_notes']}")
    if novel.get("story_memory"):
        lines.append(f"ความจำระยะยาวของเรื่อง (เหตุการณ์สะสมตั้งแต่ต้น): {novel['story_memory']}")
    threads = novel.get("open_threads") or []
    if threads:
        lines.append("ปมปริศนา / เส้นเรื่องที่ยังไม่คลี่คลาย:")
        for t in threads[:8]:
            lines.append(f"- {t}")

    # Triggered Lorebook entries
    triggered_lore = select_relevant_lore(novel, context_text, max_entries=10)
    if triggered_lore:
        lines.append(f"คลังข้อมูลโลกที่เกี่ยวข้องกับตอนนี้ ({len(triggered_lore)} รายการ):")
        for l in triggered_lore:
            lines.append(f"- [{l.get('category', 'ข้อมูล')}] {l.get('name', '')}: {l.get('content', '')}")

    # Attached Reference Files (for large detailed data)
    file_refs = select_relevant_file_refs(novel, context_text)
    if file_refs:
        lines.append(f"\n=== ข้อมูลอ้างอิงจากไฟล์ ({len(file_refs)} ไฟล์) ===")
        for label, excerpt in file_refs:
            lines.append(f"--- ไฟล์: {label} ---\n{excerpt}")

    all_chars = novel.get("characters") or []
    chosen_chars = select_relevant_characters(novel, context_text, max_chars=12)
    if chosen_chars:
        header = (
            f"ตัวละครที่เกี่ยวข้องในตอนนี้ (คัดมา {len(chosen_chars)} จากทั้งหมด {len(all_chars)} ตัว เพื่อรักษาความแม่นยำ):"
            if len(all_chars) > len(chosen_chars)
            else "ตัวละครหลัก:"
        )
        lines.append(header)
        chosen_names = {(c.get("name") or "").strip().lower() for c in chosen_chars}
        for c in chosen_chars:
            state_part = f" | สถานะล่าสุด: {c['current_state']}" if c.get("current_state") else ""
            lines.append(
                f"- {c.get('name', '?')} ({c.get('role', '')}): {c.get('traits', '')} | วิธีพูด: {c.get('speech_style', '')}{state_part}"
            )
        # Include relevant relationships between chosen characters
        rels = [
            r for r in (novel.get("relationships") or [])
            if (r.get("source_name") or "").strip().lower() in chosen_names
            or (r.get("target_name") or "").strip().lower() in chosen_names
        ]
        if rels:
            lines.append("ความสัมพันธ์สำคัญ:")
            for r in rels[:8]:
                lines.append(f"- {r.get('source_name')} ↔ {r.get('target_name')} ({r.get('rel_type')}): {r.get('description', '')}")

    # Few-shot Style Sample & Forbidden Clichés
    if (novel.get("style_sample") or "").strip():
        lines.append("\n=== ตัวอย่างสำนวนภาษาที่ผู้เขียนชอบ (เลียนแบบจังหวะและน้ำเสียงนี้ ห้ามลอกเนื้อหา) ===")
        lines.append(novel["style_sample"].strip()[:1400])
    if (novel.get("forbidden_words") or "").strip():
        bad = [w.strip() for w in re.split(r"[\n,]+", novel["forbidden_words"]) if w.strip()]
        if bad:
            lines.append("\n=== คำ/สำนวนต้องห้าม (ห้ามใช้เด็ดขาด!) ===")
            lines.append(", ".join(bad[:25]))
    return "\n".join(lines)


def split_prose_and_summary(raw: str, fallback_beat: str) -> tuple[str, str]:
    m = re.split(r"\n\s*---+\s*SUMMARY\s*---+\s*\n?", raw, maxsplit=1, flags=re.IGNORECASE)
    prose = m[0].strip()
    # Strip accidental markdown code fences if model wrapped prose
    prose = re.sub(r"^```(?:markdown|text|md)?\s*\n?", "", prose, flags=re.IGNORECASE)
    prose = re.sub(r"\n?```$", "", prose).strip()
    summary = m[1].strip() if len(m) > 1 and m[1].strip() else fallback_beat
    # Keep summary concise (max 450 chars)
    if len(summary) > 450:
        summary = summary[:447].rstrip() + "..."
    return prose, summary


def build_outline(
    provider: str,
    host: str,
    model: str,
    topic: str,
    genre: str,
    pov: str,
    tone: str,
    num_chapters: int,
    skill_addon: str,
    api_key: str = "",
) -> dict:
    print(f"[Novel Studio · Stage 1] Planning Story Bible + {num_chapters} chapters using '{model}' via {provider} (0 cloud tokens)...", flush=True)
    outline_sys = OUTLINE_SYSTEM + skill_addon
    user_prompt = (
        f"พล็อต/ไอเดียนิยาย: {topic}\n"
        f"แนวเรื่องที่ต้องการ: {genre}\n"
        f"มุมมองการเล่าเรื่อง: {pov}\n"
        f"โทนภาษาและอารมณ์: {tone}\n"
        f"จำนวนตอนทั้งหมดที่ต้องการ: **พอดีเป๊ะ {num_chapters} ตอน** (chapters array ต้องมีครบ {num_chapters} ตอน เรียงจากตอนที่ 1 ถึงตอนที่ {num_chapters})\n"
        f"สร้างตัวละครหลัก 3-6 ตัวที่มีมิติและเอกลักษณ์ชัดเจน"
    )
    plan = llm_chat_json(provider, host, model, outline_sys, user_prompt, api_key=api_key, num_predict=4096)
    chapters = plan.get("chapters") or []

    # Top-up if small model returned fewer chapters than requested
    if len(chapters) < num_chapters:
        print(f"[Novel Studio · Stage 1b] Model returned {len(chapters)}/{num_chapters} chapters; expanding outline...", flush=True)
        extra_prompt = (
            f"โครงเรื่องเดิมของ '{plan.get('title', topic)}' มีแค่ {len(chapters)} ตอน:\n"
            f"{json.dumps(chapters, ensure_ascii=False)}\n"
            f"กรุณาขยายและปรับโครงเรื่องให้ครบ **พอดีเป๊ะ {num_chapters} ตอน** ตั้งแต่ตอนที่ 1 ถึงตอนที่ {num_chapters} ส่งกลับเป็น JSON ที่มี key 'chapters'"
        )
        try:
            plan2 = llm_chat_json(provider, host, model, outline_sys, extra_prompt, api_key=api_key, num_predict=4096)
            if len(plan2.get("chapters") or []) > len(chapters):
                chapters = plan2["chapters"]
        except Exception as exc:
            print(f"[Warning] Outline top-up failed ({exc}); keeping {len(chapters)} chapters.", flush=True)

    normalized_chapters = []
    for idx, ch in enumerate(chapters, start=1):
        normalized_chapters.append({
            "number": idx,
            "volume": 1,
            "arc": "ภาค 1",
            "title": (ch.get("title") or f"ตอนที่ {idx}").strip(),
            "setting": (ch.get("setting") or "").strip(),
            "mood": (ch.get("mood") or "").strip(),
            "beat": (ch.get("beat") or "").strip(),
            "summary": "",
            "content": "",
            "char_count": 0,
            "status": "outline",
        })

    normalized_chars = []
    for idx, c in enumerate(plan.get("characters") or []):
        normalized_chars.append({
            "name": (c.get("name") or f"ตัวละคร {idx + 1}").strip(),
            "role": (c.get("role") or "ตัวละครหลัก").strip(),
            "tier": (c.get("tier") or ("main" if idx < 4 else "supporting")).strip(),
            "status": "active",
            "traits": (c.get("traits") or "").strip(),
            "speech_style": (c.get("speech_style") or "").strip(),
            "current_state": (c.get("current_state") or "").strip(),
        })

    return {
        "title": (plan.get("title") or topic[:48]).strip(),
        "subtitle": (plan.get("subtitle") or "").strip(),
        "genre": (plan.get("genre") or genre).strip(),
        "pov": (plan.get("pov") or pov).strip(),
        "tone": (plan.get("tone") or tone).strip(),
        "synopsis": (plan.get("synopsis") or topic).strip(),
        "world_notes": (plan.get("world_notes") or "").strip(),
        "style_notes": "",
        "story_memory": "",
        "open_threads": [],
        "premise": topic,
        "characters": normalized_chars,
        "chapters": normalized_chapters,
    }


def extend_outline(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    add_count: int,
    arc_title: str,
    volume: int,
    instruction: str,
    skill_addon: str,
    api_key: str = "",
) -> dict:
    existing = novel.get("chapters") or []
    start_num = len(existing) + 1
    end_num = start_num + add_count - 1
    print(
        f"[Novel Studio · Arc Planner] Extending outline +{add_count} chapters "
        f"(Ch.{start_num}–{end_num}, Vol.{volume}, Arc='{arc_title or 'ภาคถัดไป'}') using '{model}' via {provider}...",
        flush=True,
    )

    recent_recaps = []
    for i in range(max(0, len(existing) - 6), len(existing)):
        pch = existing[i]
        txt = pch.get("summary") or pch.get("beat") or ""
        if txt:
            recent_recaps.append(f"ตอนที่ {i + 1} ({pch.get('title', '')}): {txt}")

    ctx_text = " ".join(recent_recaps) + " " + arc_title + " " + instruction
    user_parts = [
        "=== STORY BIBLE & LONG-TERM MEMORY ===",
        format_story_bible(novel, ctx_text),
        "",
        "=== เหตุการณ์ในตอนล่าสุด ===",
        "\n".join(recent_recaps) if recent_recaps else "(ยังไม่มีตอนก่อนหน้า)",
        "",
        f"=== โจทย์ภาคถัดไป: ตอนที่ {start_num} ถึงตอนที่ {end_num} (ทั้งหมด {add_count} ตอน) ===",
        f"เล่มที่: {volume} | ชื่อภาค/อาร์ก: {arc_title or f'ภาคต่อ (ตอนที่ {start_num}–{end_num})'}",
    ]
    if instruction.strip():
        user_parts.append(f"ทิศทาง/คำสั่งสำหรับภาคนี้: {instruction.strip()}")
    user_parts.append(
        f"\nกรุณาวางโครงเรื่องต่ออีก **พอดีเป๊ะ {add_count} ตอน** (chapters array ยาว {add_count} รายการ) "
        f"ให้เข้มข้น ต่อเนื่องจากตอนที่ {start_num - 1} และพัฒนาปมหลักของเรื่อง"
    )

    res = llm_chat_json(
        provider,
        host,
        model,
        EXTEND_OUTLINE_SYSTEM + skill_addon,
        "\n".join(user_parts),
        api_key=api_key,
        num_predict=4096,
    )
    new_chapters = res.get("chapters") or []
    for offset, ch in enumerate(new_chapters):
        num = start_num + offset
        existing.append({
            "number": num,
            "volume": volume,
            "arc": arc_title.strip(),
            "title": (ch.get("title") or f"ตอนที่ {num}").strip(),
            "setting": (ch.get("setting") or "").strip(),
            "mood": (ch.get("mood") or "").strip(),
            "beat": (ch.get("beat") or "").strip(),
            "summary": "",
            "content": "",
            "char_count": 0,
            "status": "outline",
        })
    novel["chapters"] = existing

    # Merge newly introduced characters without duplicating existing names
    existing_names = {(c.get("name") or "").strip().lower() for c in (novel.get("characters") or [])}
    added_chars = 0
    for nc in res.get("new_characters") or []:
        name = (nc.get("name") or "").strip()
        if not name or name.lower() in existing_names:
            continue
        existing_names.add(name.lower())
        novel.setdefault("characters", []).append({
            "name": name,
            "role": (nc.get("role") or "ตัวละครรอง").strip(),
            "tier": (nc.get("tier") or "supporting").strip(),
            "status": "active",
            "traits": (nc.get("traits") or "").strip(),
            "speech_style": (nc.get("speech_style") or "").strip(),
            "current_state": (nc.get("current_state") or "").strip(),
        })
        added_chars += 1

    print(
        f"[Novel Studio · Arc Planner] Added {len(new_chapters)} chapters (total {len(existing)}) "
        f"and {added_chars} new character(s).",
        flush=True,
    )
    return novel


def update_long_term_memory(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    api_key: str = "",
) -> None:
    """Compactly updates story_memory, open_threads, and character current_state after a chapter is written."""
    ch = novel["chapters"][chapter_index]
    summary = (ch.get("summary") or ch.get("beat") or "").strip()
    if not summary:
        return
    try:
        existing_char_names = [
            (c.get("name") or "").strip()
            for c in (novel.get("characters") or [])
            if (c.get("name") or "").strip()
        ]
        prose_excerpt = (ch.get("content") or "").strip()[:3000]
        user_prompt = (
            f"ความจำระยะยาวเดิมของเรื่อง:\n{novel.get('story_memory') or '(ยังไม่มี)'}\n\n"
            f"ปมที่ยังไม่คลายเดิม:\n{json.dumps(novel.get('open_threads') or [], ensure_ascii=False)}\n\n"
            f"รายชื่อตัวละครที่มีอยู่แล้วใน Story Bible (ห้ามใส่ซ้ำใน new_characters):\n"
            f"{', '.join(existing_char_names) if existing_char_names else '(ยังไม่มี)'}\n\n"
            f"สรุปเหตุการณ์ใหม่ในตอนที่ {chapter_index + 1} ({ch.get('title', '')}):\n{summary}\n\n"
            + (f"เนื้อหาบางส่วนของตอนนี้ (สำหรับตรวจหาตัวละครใหม่ที่มีบทบาท):\n{prose_excerpt}\n\n" if prose_excerpt else "")
            + f"กรุณาอัปเดต story_memory (กระชับไม่เกิน 900 ตัวอักษร), open_threads (ลบปมที่คลายแล้ว เพิ่มปมใหม่), "
            f"character_updates (เฉพาะตัวละครเดิมที่มีความเปลี่ยนแปลงสำคัญ), "
            f"new_characters (เฉพาะตัวละครใหม่ที่มีชื่อและบทบาทชัดเจนในตอนนี้ ไม่รวมตัวประกอบผ่านฉาก), "
            f"และ new_relationships (ความสัมพันธ์ใหม่ที่เกิดขึ้นระหว่างตัวละครในตอนนี้)"
        )
        upd = llm_chat_json(
            provider,
            host,
            model,
            MEMORY_UPDATE_SYSTEM,
            user_prompt,
            api_key=api_key,
            num_predict=1536,
            retries=2,
        )
        if upd.get("story_memory"):
            novel["story_memory"] = str(upd["story_memory"]).strip()[:1200]
        if isinstance(upd.get("open_threads"), list):
            novel["open_threads"] = [str(t).strip() for t in upd["open_threads"] if str(t).strip()][:10]
        char_map = {(c.get("name") or "").strip().lower(): c for c in (novel.get("characters") or [])}
        if isinstance(upd.get("character_updates"), list):
            for cu in upd["character_updates"]:
                if not isinstance(cu, dict):
                    continue
                cname = (cu.get("name") or "").strip().lower()
                cstate = (cu.get("current_state") or "").strip()
                if cname in char_map and cstate:
                    char_map[cname]["current_state"] = cstate
        added_chars = 0
        if isinstance(upd.get("new_characters"), list):
            for nc in upd["new_characters"]:
                if not isinstance(nc, dict):
                    continue
                name = (nc.get("name") or "").strip()
                if not name or name.lower() in char_map:
                    continue
                tier = (nc.get("tier") or "supporting").strip().lower()
                if tier not in ("main", "supporting", "minor"):
                    tier = "supporting"
                new_char = {
                    "name": name,
                    "role": (nc.get("role") or "ตัวละครรอง").strip(),
                    "tier": tier,
                    "status": "active",
                    "traits": (nc.get("traits") or "").strip(),
                    "speech_style": (nc.get("speech_style") or "").strip(),
                    "current_state": (nc.get("current_state") or "").strip(),
                }
                novel.setdefault("characters", []).append(new_char)
                char_map[name.lower()] = new_char
                added_chars += 1
        added_rels = 0
        if isinstance(upd.get("new_relationships"), list):
            existing_rel_pairs = {
                frozenset((
                    (r.get("source_name") or "").strip().lower(),
                    (r.get("target_name") or "").strip().lower(),
                ))
                for r in (novel.get("relationships") or [])
                if (r.get("source_name") or "").strip() and (r.get("target_name") or "").strip()
            }
            for nr in upd["new_relationships"]:
                if not isinstance(nr, dict):
                    continue
                src_key = (nr.get("source_name") or "").strip().lower()
                tgt_key = (nr.get("target_name") or "").strip().lower()
                if not src_key or not tgt_key or src_key == tgt_key:
                    continue
                if src_key not in char_map or tgt_key not in char_map:
                    continue
                pair = frozenset((src_key, tgt_key))
                if pair in existing_rel_pairs:
                    continue
                novel.setdefault("relationships", []).append({
                    "source_name": char_map[src_key]["name"],
                    "target_name": char_map[tgt_key]["name"],
                    "rel_type": (nr.get("rel_type") or "พันธมิตร").strip(),
                    "description": (nr.get("description") or "").strip(),
                })
                existing_rel_pairs.add(pair)
                added_rels += 1
        print(
            f"[Novel Studio · Memory] Updated Long-Term Memory ({len(novel.get('story_memory', ''))} chars, "
            f"{len(novel.get('open_threads', []))} open threads, +{added_chars} new character(s), +{added_rels} new relationship(s)).",
            flush=True,
        )
    except Exception as exc:
        print(f"[Novel Studio · Memory] Skipped memory update ({exc}); continuing safely.", flush=True)


def write_single_chapter(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    length_key: str,
    skill_addon: str,
    extra_instruction: str = "",
    api_key: str = "",
) -> dict:
    chapters = novel.get("chapters") or []
    ch = chapters[chapter_index]
    total = len(chapters)
    preset = LENGTH_PRESETS.get(length_key, LENGTH_PRESETS["medium"])

    # Gather rolling recaps of up to 6 previous chapters + last 500 chars of immediately preceding chapter
    prev_recaps = []
    start_recap = max(0, chapter_index - 6)
    for i in range(start_recap, chapter_index):
        pch = chapters[i]
        recap_txt = pch.get("summary") or pch.get("beat") or ""
        if recap_txt:
            prev_recaps.append(f"ตอนที่ {i + 1} ({pch.get('title', '')}): {recap_txt}")

    prev_tail = ""
    if chapter_index > 0:
        prev_content = (chapters[chapter_index - 1].get("content") or "").strip()
        if prev_content:
            prev_tail = prev_content[-550:]

    next_hint = ""
    if chapter_index + 1 < total:
        nch = chapters[chapter_index + 1]
        next_hint = f"ตอนถัดไป (ตอนที่ {chapter_index + 2} — {nch.get('title', '')}): {nch.get('beat', '')}"

    print(
        f"[Novel Studio · Chapter {chapter_index + 1}/{total}] Writing '{ch.get('title', '')}' "
        f"(target ~{preset['target_chars']} chars, model='{model}')...",
        flush=True,
    )

    sys_prompt = CHAPTER_SYSTEM + skill_addon
    context_text = " ".join([
        ch.get("title", ""),
        ch.get("setting", ""),
        ch.get("beat", ""),
        " ".join(prev_recaps),
    ])
    user_parts = [
        "=== STORY BIBLE & LONG-TERM MEMORY ===",
        format_story_bible(novel, context_text),
        "",
        "=== ความต่อเนื่องจากตอนก่อนหน้า ===",
        "\n".join(prev_recaps) if prev_recaps else "(นี่คือตอนแรกของเรื่อง — เปิดเรื่องให้ดึงดูดตั้งแต่วรรคแรก!)",
    ]
    if prev_tail:
        user_parts.extend(["", "=== ย่อหน้าสุดท้ายของตอนก่อนหน้า (เขียนต่อให้ลื่นไหลทันที) ===", prev_tail])

    user_parts.extend([
        "",
        f"=== โจทย์ของตอนนี้: ตอนที่ {chapter_index + 1} จากทั้งหมด {total} ตอน ===",
        f"ชื่อตอน: {ch.get('title', f'ตอนที่ {chapter_index + 1}')}",
        f"สถานที่/ช่วงเวลา: {ch.get('setting', '-')}",
        f"บรรยากาศ: {ch.get('mood', '-')}",
        f"โครงเรื่องของตอนนี้: {ch.get('beat', '')}",
    ])
    if next_hint:
        user_parts.append(f"ทิศทางเชื่อมไปตอนถัดไป: {next_hint}")
    else:
        user_parts.append("หมายเหตุ: นี่คือ **ตอนจบ** ของนิยาย กรุณาคลี่คลายปมและปิดเรื่องอย่างสมบูรณ์ประทับใจ")

    if extra_instruction.strip():
        user_parts.append(f"คำสั่งเพิ่มเติมจากผู้เขียน: {extra_instruction.strip()}")

    user_parts.append(
        f"\nกรุณาเขียนเนื้อหานิยายตอนนี้ให้ครบถ้วนสมบูรณ์ ความยาวประมาณ {preset['target_chars']} ตัวอักษรภาษาไทยขึ้นไป "
        f"(อย่างน้อย {preset['min_chars']} ตัวอักษร) ลงรายละเอียดฉาก อารมณ์ และบทสนทนาอย่างเต็มอิ่ม "
        f"แล้วปิดท้ายด้วยบรรทัด ---SUMMARY--- ตามด้วยสรุปตอนสั้น ๆ 2-3 ประโยค"
    )

    num_ctx = int(novel.get("llm_num_ctx") or 16384)
    temp = float(novel.get("llm_temperature") if novel.get("llm_temperature") is not None else 0.76)
    raw = llm_chat(
        provider,
        host,
        model,
        sys_prompt,
        "\n".join(user_parts),
        api_key=api_key,
        as_json=False,
        num_predict=preset["num_predict"],
        num_ctx=num_ctx,
        temperature=temp,
    )
    prose, summary = split_prose_and_summary(raw, ch.get("beat", ""))
    ch["content"] = prose
    ch["summary"] = summary
    ch["char_count"] = len(prose)
    ch["status"] = "draft"
    print(f"[Novel Studio · Chapter {chapter_index + 1}/{total}] Done ({len(prose):,} chars).", flush=True)
    if novel.get("auto_polish"):
        polish_single_chapter(provider, host, model, novel, chapter_index, skill_addon, "", api_key)
    update_long_term_memory(provider, host, model, novel, chapter_index, api_key)
    return ch


def polish_single_chapter(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    skill_addon: str,
    extra_instruction: str = "",
    api_key: str = "",
) -> dict:
    ch = novel["chapters"][chapter_index]
    content = (ch.get("content") or "").strip()
    if not content:
        raise ValueError(f"Chapter {chapter_index + 1} has no content to polish yet.")

    print(
        f"[Novel Studio · Polish] Refining chapter {chapter_index + 1}: '{ch.get('title', '')}' "
        f"({len(content):,} chars) using '{model}' via {provider}...",
        flush=True,
    )
    is_fix_only = extra_instruction.strip().startswith("[FIX_ONLY]")
    clean_inst = extra_instruction.strip().removeprefix("[FIX_ONLY]").strip()
    if is_fix_only:
        patch_sys = (
            "You are a surgical Thai novel continuity & plot-hole editor. "
            "Return ONLY valid JSON: {\"patches\": [{\"find\": \"exact substring from original text\", \"replace\": \"fixed text\"}]}.\n"
            "Rules:\n"
            "1. Apply the recommendations to THIS chapter (fix contradictions, weave in missing character beats/mentions, adjust pacing/events as advised).\n"
            "2. `find` MUST be copied verbatim from the original text so exact string replace succeeds.\n"
            "3. You may expand a matched paragraph in `replace` to weave in new details or transitions required by the recommendations.\n"
            "4. Do NOT rewrite untouched parts of the chapter. Always return at least 1 patch if any recommendation applies to this chapter."
        )
        patch_user = (
            f"ชื่อเรื่อง: {novel.get('title', '')} | ตอนที่ {chapter_index + 1}: {ch.get('title', '')}\n\n"
            f"=== คำแนะนำที่ต้องแก้ไข ===\n{clean_inst}\n\n"
            f"=== เนื้อหานิยายต้นฉบับ ===\n{content}\n\n"
            f"ส่งกลับเฉพาะ JSON patches สำหรับจุดที่ต้องแก้:"
        )
        applied = 0
        patches = []
        patched = content
        try:
            res = llm_chat_json(
                provider, host, model, patch_sys, patch_user,
                api_key=api_key, num_predict=2400, retries=2,
            )
            patches = [p for p in (res.get("patches") or []) if isinstance(p, dict)]
            for p in patches:
                find_s = (p.get("find") or "").strip()
                rep_s = (p.get("replace") or "").strip()
                if not find_s or not rep_s or find_s == rep_s:
                    continue
                if find_s in patched:
                    patched = patched.replace(find_s, rep_s, 1)
                    applied += 1
                else:
                    pat = r"\s+".join(re.escape(tok) for tok in find_s.split())
                    m = re.search(pat, patched) if pat else None
                    if m:
                        patched = patched[:m.start()] + rep_s + patched[m.end():]
                        applied += 1
        except Exception as exc:
            print(f"[Novel Studio · Fix] Surgical patch JSON failed ({exc}); falling back to full revision.", flush=True)

        if applied > 0 and patched.strip() != content.strip():
            ch["content"] = patched
            ch["char_count"] = len(patched)
            print(f"[Novel Studio · Fix] Applied {applied}/{len(patches)} surgical patch(es) ({len(patched):,} chars).", flush=True)
            return ch

        print(
            f"[Novel Studio · Fix] Surgical patches applied {applied}/{len(patches)} — "
            f"falling back to full chapter revision to apply recommendations...",
            flush=True,
        )
        fix_sys = (
            "คุณคือบรรณาธิการนิยายภาษาไทยมืออาชีพ หน้าที่ของคุณคือปรับแก้เนื้อหานิยายตอนนี้ให้เป็นไปตามคำแนะนำ/รายงานตรวจพล็อตอย่างชัดเจน "
            "โดยยังคงโครงเรื่องหลัก ตัวละคร และสำนวนภาษาเดิมของนักเขียนไว้ให้มากที่สุด\n"
            "กติกา:\n"
            "1. ต้องแก้ไข/เพิ่มเติมเนื้อหาตามคำแนะนำอย่างเป็นรูปธรรม (เช่น แก้จุดขัดแย้ง เพิ่มฉาก/บทสนทนาเชื่อมโยงตัวละครที่หายไป หรือปรับจังหวะอารมณ์ตามที่แนะนำ)\n"
            "2. ส่งกลับเฉพาะเนื้อหานิยายที่ปรับแก้สมบูรณ์แล้วทั้งตอน ห้ามใส่คำอธิบายหรือหัวข้อรายงานปนมา"
        ) + skill_addon
        fix_user = (
            f"ชื่อเรื่อง: {novel.get('title', '')} | แนว: {novel.get('genre', '')} | โทน: {novel.get('tone', '')}\n"
            f"ตอนที่ {chapter_index + 1}: {ch.get('title', '')}\n\n"
            f"=== คำแนะนำ/รายงานที่ต้องปรับแก้ ===\n{clean_inst}\n\n"
            f"=== เนื้อหานิยายต้นฉบับ ===\n{content}\n\n"
            f"กรุณาปรับแก้เนื้อหานิยายตอนนี้ตามคำแนะนำข้างต้น และส่งกลับเนื้อหาฉบับสมบูรณ์ทั้งตอน:"
        )
        est_tokens = max(3200, min(8000, int(len(content) * 1.5)))
        revised = llm_chat(
            provider,
            host,
            model,
            fix_sys,
            fix_user,
            api_key=api_key,
            as_json=False,
            num_predict=est_tokens,
            temperature=0.6,
        ).strip()
        if revised:
            ch["content"] = revised
            ch["char_count"] = len(revised)
            print(f"[Novel Studio · Fix] Full revision completed ({len(revised):,} chars).", flush=True)
        return ch

    sys_prompt = POLISH_SYSTEM + skill_addon
    user_prompt = (
        f"ชื่อเรื่อง: {novel.get('title', '')} | แนว: {novel.get('genre', '')} | โทน: {novel.get('tone', '')}\n"
        f"ตอนที่ {chapter_index + 1}: {ch.get('title', '')}\n"
    )
    if clean_inst:
        user_prompt += f"คำสั่งเกลาเพิ่มเติม: {clean_inst}\n"
    user_prompt += f"\n=== เนื้อหานิยายต้นฉบับ ===\n{content}\n\nกรุณาเกลาภาษาและส่งกลับเนื้อหานิยายที่สมบูรณ์ทั้งตอน:"

    est_tokens = max(3200, min(8000, int(len(content) * 1.4)))
    polished = llm_chat(
        provider,
        host,
        model,
        sys_prompt,
        user_prompt,
        api_key=api_key,
        as_json=False,
        num_predict=est_tokens,
        temperature=0.62,
    )
    polished = re.sub(r"^```(?:markdown|text|md)?\s*\n?", "", polished, flags=re.IGNORECASE)
    polished = re.sub(r"\n?```$", "", polished).strip()
    ch["content"] = polished
    ch["char_count"] = len(polished)
    ch["status"] = "polished"
    print(f"[Novel Studio · Polish] Done ({len(polished):,} chars).", flush=True)
    return ch


def continue_single_chapter(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    skill_addon: str,
    extra_instruction: str = "",
    api_key: str = "",
) -> dict:
    ch = novel["chapters"][chapter_index]
    existing = (ch.get("content") or "").strip()
    if not existing:
        return write_single_chapter(provider, host, model, novel, chapter_index, "medium", skill_addon, extra_instruction, api_key)

    print(
        f"[Novel Studio · Continue] Continuing chapter {chapter_index + 1}: '{ch.get('title', '')}' "
        f"from {len(existing):,} chars using '{model}' via {provider}...",
        flush=True,
    )
    tail = existing[-1800:]
    ctx_text = f"{ch.get('title', '')} {ch.get('beat', '')} {tail}"
    user_parts = [
        "=== STORY BIBLE & LONG-TERM MEMORY ===",
        format_story_bible(novel, ctx_text),
        "",
        f"=== ตอนที่ {chapter_index + 1}: {ch.get('title', '')} ===",
        f"โครงเรื่องย่อของตอนนี้: {ch.get('beat', '')}",
        "",
        "=== เนื้อหาส่วนล่าสุดที่เขียนค้างไว้ ===",
        tail,
    ]
    if extra_instruction.strip():
        user_parts.append(f"\nคำสั่งเพิ่มเติมสำหรับช่วงที่เขียนต่อ: {extra_instruction.strip()}")
    user_parts.append("\nกรุณาเขียนเนื้อหานิยายต่อจากจุดนี้ให้ลื่นไหลอีกประมาณ 1,200–2,000 ตัวอักษรภาษาไทย:")

    addon = llm_chat(
        provider,
        host,
        model,
        CONTINUE_SYSTEM + skill_addon,
        "\n".join(user_parts),
        api_key=api_key,
        as_json=False,
        num_predict=2800,
        temperature=0.76,
    )
    addon = re.sub(r"^```(?:markdown|text|md)?\s*\n?", "", addon, flags=re.IGNORECASE)
    addon = re.sub(r"\n?```$", "", addon).strip()
    combined = existing + "\n\n" + addon
    ch["content"] = combined
    ch["char_count"] = len(combined)
    if ch.get("status") == "outline":
        ch["status"] = "draft"
    print(f"[Novel Studio · Continue] Added +{len(addon):,} chars (total {len(combined):,} chars).", flush=True)
    return ch


def rewrite_selection_passage(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    selection_text: str,
    skill_addon: str,
    extra_instruction: str = "",
    api_key: str = "",
) -> str:
    ch = novel["chapters"][chapter_index]
    print(
        f"[Novel Studio · Rewrite Selection] Rewriting {len(selection_text):,} chars in chapter {chapter_index + 1} "
        f"using '{model}' via {provider}...",
        flush=True,
    )
    user_prompt = (
        f"ชื่อเรื่อง: {novel.get('title', '')} | แนว: {novel.get('genre', '')} | มุมมอง: {novel.get('pov', '')} | โทน: {novel.get('tone', '')}\n"
        f"ตอนที่ {chapter_index + 1}: {ch.get('title', '')}\n"
        f"คำสั่งรีไรต์: {extra_instruction.strip() or 'เกลาภาษาให้ลื่นไหล เห็นภาพ และเป็นธรรมชาติมากขึ้น'}\n\n"
        f"=== ท่อนที่ต้องการรีไรต์ ===\n{selection_text}\n\n"
        f"ส่งกลับเฉพาะท่อนที่รีไรต์ใหม่แล้ว:"
    )
    rewritten = llm_chat(
        provider,
        host,
        model,
        REWRITE_SELECTION_SYSTEM + skill_addon,
        user_prompt,
        api_key=api_key,
        as_json=False,
        num_predict=max(1200, min(4096, int(len(selection_text) * 2.2))),
        temperature=0.68,
    )
    rewritten = re.sub(r"^```(?:markdown|text|md)?\s*\n?", "", rewritten, flags=re.IGNORECASE)
    rewritten = re.sub(r"\n?```$", "", rewritten).strip()
    print(f"[Novel Studio · Rewrite Selection] Done ({len(rewritten):,} chars).", flush=True)
    return rewritten


def check_chapter_continuity(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    api_key: str = "",
) -> str:
    ch = novel["chapters"][chapter_index]
    content = (ch.get("content") or "").strip()
    if not content:
        return "ตอนนี้ยังไม่มีเนื้อหาให้ตรวจสอบครับ"
    print(
        f"[Novel Studio · Continuity Check] Inspecting chapter {chapter_index + 1}: '{ch.get('title', '')}' "
        f"using '{model}' via {provider}...",
        flush=True,
    )
    ctx_text = f"{ch.get('title', '')} {ch.get('beat', '')} {content[:2500]}"
    user_prompt = (
        "=== STORY BIBLE & LONG-TERM MEMORY ===\n"
        + format_story_bible(novel, ctx_text)
        + f"\n\n=== เนื้อหาตอนที่ {chapter_index + 1}: {ch.get('title', '')} ===\n"
        + content[:7000]
        + "\n\nกรุณาตรวจสอบความต่อเนื่อง จุดขัดแย้ง พล็อตหลุด และให้คำแนะนำ:"
    )
    report = llm_chat(
        provider,
        host,
        model,
        CONTINUITY_SYSTEM,
        user_prompt,
        api_key=api_key,
        as_json=False,
        num_predict=2400,
        temperature=0.35,
    )
    print("[Novel Studio · Continuity Check] Report ready.", flush=True)
    return report


AUTO_CHARACTERS_SYSTEM = """You are a Thai novel continuity editor extracting all named characters with a real role from THIS novel's chapters only.
Return ONLY valid JSON:
{
  "characters": [
    {
      "name": "ชื่อตัวละคร (ห้ามซ้ำกับรายชื่อที่มีอยู่แล้ว และไม่รวมตัวประกอบผ่านฉากที่ไม่มีชื่อ)",
      "role": "บทบาทในเรื่อง",
      "tier": "เลือก 1 ค่าจาก: main | supporting | minor",
      "traits": "นิสัย จุดเด่น หรือข้อมูลสำคัญที่ปรากฏในเรื่อง",
      "speech_style": "ลักษณะคำพูด (ถ้าปรากฏ)",
      "current_state": "สถานะล่าสุดในเรื่อง"
    }
  ]
}
CRITICAL: Extract ONLY characters that actually appear in the provided text of THIS novel."""


def auto_extract_characters(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    api_key: str = "",
) -> int:
    chapters = novel.get("chapters") or []
    if not chapters:
        print("[Novel Studio · Characters] No chapters to scan.", flush=True)
        return 0
    print(f"[Novel Studio · Characters] Scanning {len(chapters)} chapter(s) of '{novel.get('title', '')}' using '{model}'...", flush=True)
    existing_names = [
        (c.get("name") or "").strip()
        for c in (novel.get("characters") or [])
        if (c.get("name") or "").strip()
    ]
    per_ch_budget = max(220, min(900, 6800 // max(1, len(chapters))))
    snippets: list[str] = []
    for i, ch in enumerate(chapters):
        piece = (ch.get("summary") or "").strip()
        content = (ch.get("content") or "").strip()
        beat = (ch.get("beat") or "").strip()
        text = piece or beat
        if content:
            text = (text + "\n" + content[:per_ch_budget]).strip() if text else content[:per_ch_budget]
        if text:
            snippets.append(f"[ตอนที่ {i + 1}: {ch.get('title', '')}]\n{text[:per_ch_budget]}")
    joined = "\n\n".join(snippets)[:7500]
    if not joined:
        print("[Novel Studio · Characters] Chapters have no text to scan.", flush=True)
        return 0
    user_prompt = (
        f"ชื่อเรื่อง: {novel.get('title', '')}\n"
        f"เรื่องย่อ: {novel.get('synopsis', '')}\n\n"
        f"รายชื่อตัวละครที่มีอยู่แล้วในเรื่องนี้ (ห้ามใส่ซ้ำ):\n"
        f"{', '.join(existing_names) if existing_names else '(ยังไม่มี)'}\n\n"
        f"เนื้อหาและสรุปตอนของเรื่องนี้:\n{joined}\n\n"
        f"กรุณาสกัดรายชื่อตัวละครที่มีชื่อและบทบาทชัดเจนในเรื่องนี้ (เฉพาะตัวที่ยังไม่อยู่ในรายชื่อเดิม):"
    )
    res = llm_chat_json(
        provider,
        host,
        model,
        AUTO_CHARACTERS_SYSTEM,
        user_prompt,
        api_key=api_key,
        num_predict=2200,
        retries=2,
    )
    existing_set = {n.lower() for n in existing_names}
    added = 0
    for nc in res.get("characters") or []:
        if not isinstance(nc, dict):
            continue
        name = (nc.get("name") or "").strip()
        if not name or name.lower() in existing_set:
            continue
        tier = (nc.get("tier") or "supporting").strip().lower()
        if tier not in ("main", "supporting", "minor"):
            tier = "supporting"
        novel.setdefault("characters", []).append({
            "name": name,
            "role": (nc.get("role") or "ตัวละครรอง").strip(),
            "tier": tier,
            "status": "active",
            "traits": (nc.get("traits") or "").strip(),
            "speech_style": (nc.get("speech_style") or "").strip(),
            "current_state": (nc.get("current_state") or "").strip(),
        })
        existing_set.add(name.lower())
        added += 1
    print(f"[Novel Studio · Characters] Extracted +{added} new character(s) for '{novel.get('title', '')}'.", flush=True)
    return added


AUTO_RELATIONS_SYSTEM = """You are a Thai novel continuity analyst mapping character relationships from a Story Bible and chapter summaries.
Return ONLY valid JSON:
{
  "relationships": [
    {
      "source_name": "ชื่อตัวละคร A (ต้องตรงกับรายชื่อตัวละครที่มีอยู่ 100%)",
      "target_name": "ชื่อตัวละคร B (ต้องตรงกับรายชื่อตัวละครที่มีอยู่ 100% และไม่ซ้ำกับ A)",
      "rel_type": "เลือก 1 ค่าจาก: พันธมิตร | ความรัก/เคมี | คู่ปรับ/ศัตรู | ครอบครัว | ความลับ",
      "description": "สรุปความสัมพันธ์สั้น ๆ ชัดเจน (1 ประโยค)"
    }
  ]
}
CRITICAL: Use ONLY exact character names from the provided list. Do NOT invent new names."""


def auto_generate_relationships(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    api_key: str = "",
) -> int:
    chars = novel.get("characters") or []
    if len(chars) < 2:
        print("[Novel Studio · Relations] Need at least 2 characters.", flush=True)
        return 0
    print(f"[Novel Studio · Relations] Analyzing relationships among {len(chars)} characters using '{model}'...", flush=True)
    char_lines = "\n".join(
        f"- {c.get('name', '')} ({c.get('role', '')}): {c.get('traits', '')} | สถานะ: {c.get('current_state', '')}"
        for c in chars
    )
    recaps = "\n".join(
        f"ตอนที่ {i + 1} ({ch.get('title', '')}): {(ch.get('summary') or ch.get('beat') or '')}"
        for i, ch in enumerate((novel.get("chapters") or [])[:30])
        if (ch.get("summary") or ch.get("beat"))
    )
    user_prompt = (
        f"เรื่องย่อ: {novel.get('synopsis', '')}\n"
        f"ความจำระยะยาว: {novel.get('story_memory', '')}\n\n"
        f"รายชื่อตัวละครทั้งหมด ({len(chars)} ตัว):\n{char_lines}\n\n"
        f"สรุปเหตุการณ์ในเรื่อง:\n{recaps[:4500]}\n\n"
        f"กรุณาวิเคราะห์และสร้างรายการความสัมพันธ์ที่สำคัญและมีหลักฐานรองรับจริงระหว่างตัวละครเหล่านี้:"
    )
    res = llm_chat_json(
        provider,
        host,
        model,
        AUTO_RELATIONS_SYSTEM,
        user_prompt,
        api_key=api_key,
        num_predict=1800,
        retries=2,
    )
    char_map = {(c.get("name") or "").strip().lower(): (c.get("name") or "").strip() for c in chars if (c.get("name") or "").strip()}
    existing_pairs = {
        frozenset((
            (r.get("source_name") or "").strip().lower(),
            (r.get("target_name") or "").strip().lower(),
        ))
        for r in (novel.get("relationships") or [])
        if (r.get("source_name") or "").strip() and (r.get("target_name") or "").strip()
    }
    valid_types = {"พันธมิตร", "ความรัก/เคมี", "คู่ปรับ/ศัตรู", "ครอบครัว", "ความลับ"}
    added = 0
    for nr in res.get("relationships") or []:
        if not isinstance(nr, dict):
            continue
        sk = (nr.get("source_name") or "").strip().lower()
        tk = (nr.get("target_name") or "").strip().lower()
        if not sk or not tk or sk == tk or sk not in char_map or tk not in char_map:
            continue
        pair = frozenset((sk, tk))
        if pair in existing_pairs:
            continue
        rtype = (nr.get("rel_type") or "พันธมิตร").strip()
        if rtype not in valid_types:
            rtype = "พันธมิตร"
        novel.setdefault("relationships", []).append({
            "source_name": char_map[sk],
            "target_name": char_map[tk],
            "rel_type": rtype,
            "description": (nr.get("description") or "").strip(),
        })
        existing_pairs.add(pair)
        added += 1
    print(f"[Novel Studio · Relations] Added {added} new relationship(s).", flush=True)
    return added


def generate_chapter_illustration(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    api_key: str = "",
) -> str:
    ch = novel["chapters"][chapter_index]
    print(
        f"[Novel Studio · Illustration] Drawing SVG for chapter {chapter_index + 1}: '{ch.get('title', '')}' "
        f"using '{model}' via {provider}...",
        flush=True,
    )
    excerpt = (ch.get("summary") or ch.get("beat") or (ch.get("content") or "")[:900]).strip()
    user_prompt = (
        f"ชื่อเรื่อง: {novel.get('title', '')} ({novel.get('genre', '')})\n"
        f"ตอนที่ {chapter_index + 1}: {ch.get('title', '')}\n"
        f"สถานที่/ช่วงเวลา: {ch.get('setting', '-')}\n"
        f"บรรยากาศ: {ch.get('mood', '-')}\n"
        f"เหตุการณ์สำคัญในตอนนี้: {excerpt}\n\n"
        f"กรุณาวาดภาพประกอบหัวตอนแบบ SVG (viewBox='0 0 800 320') ที่สื่อถึงฉากและบรรยากาศของตอนนี้โดยตรง ส่งกลับเฉพาะโค้ด <svg>...</svg> เท่านั้น:"
    )
    raw = llm_chat(
        provider,
        host,
        model,
        ILLUSTRATION_SYSTEM,
        user_prompt,
        api_key=api_key,
        as_json=False,
        num_predict=2200,
        temperature=0.65,
    )
    m = re.search(r"<svg\b[\s\S]*?</svg>", raw, flags=re.IGNORECASE)
    svg = m.group(0).strip() if m else ""
    if svg:
        svg = re.sub(r"<script\b[\s\S]*?</script>", "", svg, flags=re.IGNORECASE)
        svg = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", svg, flags=re.IGNORECASE)
    print(f"[Novel Studio · Illustration] Done ({len(svg):,} chars).", flush=True)
    return svg


def check_novel_plot_holes(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    api_key: str = "",
) -> str:
    """Checks cross-chapter plot holes using compact chapter summaries (single LLM call, low resource)."""
    chapters = novel.get("chapters") or []
    if not chapters:
        return "ยังไม่มีตอนให้ตรวจสอบครับ"
    print(f"[Novel Studio · Plot-Hole Audit] Auditing {len(chapters)} chapters using '{model}' via {provider}...", flush=True)
    summary_lines = []
    used = 0
    for ch in chapters:
        txt = (ch.get("summary") or ch.get("beat") or "").strip()
        if not txt:
            continue
        line = f"- ตอนที่ {ch.get('number', '?')} ({ch.get('title', '')}): {txt[:320]}"
        if used + len(line) > 12000:
            summary_lines.append("... (ตัดบางส่วนเพื่อไม่ให้เกิน context)")
            break
        summary_lines.append(line)
        used += len(line) + 1

    user_prompt = (
        "=== STORY BIBLE & LONG-TERM MEMORY ===\n"
        + format_story_bible(novel, "\n".join(summary_lines[:15]))
        + f"\n\n=== สรุปเหตุการณ์ทุกตอน ({len(summary_lines)} ตอน) ===\n"
        + "\n".join(summary_lines)
        + "\n\nกรุณาตรวจสอบ **พล็อตหลุดและความขัดแย้งข้ามตอนทั้งเรื่อง** ตอบเป็นข้อ ๆ ภาษาไทยกระชับ:\n"
        + "1. ⚠️ พล็อตหลุด / เหตุการณ์ขัดแย้งกันเองระหว่างตอน (ระบุเลขตอนให้ชัด ถ้าไม่มีให้บอกว่าไม่พบ)\n"
        + "2. 🧵 ปมที่ปูไว้แล้วถูกลืม หรือตัวละครที่หายไปดื้อ ๆ\n"
        + "3. 💡 ข้อเสนอแนะการอุดรอยโหว่ (สั้น ๆ 2–3 ข้อ)"
    )
    report = llm_chat(
        provider,
        host,
        model,
        CONTINUITY_SYSTEM,
        user_prompt,
        api_key=api_key,
        as_json=False,
        num_predict=2000,
        num_ctx=int(novel.get("llm_num_ctx") or 16384),
        temperature=0.3,
    )
    print("[Novel Studio · Plot-Hole Audit] Report ready.", flush=True)
    return report


def suggest_chapter_titles(
    provider: str,
    host: str,
    model: str,
    novel: dict,
    chapter_index: int,
    api_key: str = "",
) -> list[dict]:
    ch = novel["chapters"][chapter_index]
    print(f"[Novel Studio · Title Suggester] Generating 5 title options for chapter {chapter_index + 1}...", flush=True)
    body_excerpt = (ch.get("content") or "").strip()[:2400]
    user_prompt = (
        f"ชื่อนิยาย: {novel.get('title', '')} | แนว: {novel.get('genre', '')} | โทน: {novel.get('tone', '')}\n"
        f"รูปแบบชื่อตอนที่ต้องการ: {novel.get('title_style') or 'สั้นคม ชวนสงสัย (2-6 คำ)'}\n"
        f"ตอนที่ {chapter_index + 1} (ชื่อเดิม: {ch.get('title', '')})\n"
        f"โครงเรื่องย่อ: {ch.get('beat', '')}\n"
        + (f"\nเนื้อหาบางส่วน:\n{body_excerpt}\n" if body_excerpt else "")
        + "\nกรุณาเสนอ 5 ชื่อตอนภาษาไทยที่โดดเด่นและเข้ากับเรื่องที่สุด (ไม่ต้องใส่คำว่า 'ตอนที่ X:' นำหน้า)"
    )
    res = llm_chat_json(
        provider,
        host,
        model,
        SUGGEST_TITLES_SYSTEM,
        user_prompt,
        api_key=api_key,
        num_predict=1024,
        num_ctx=int(novel.get("llm_num_ctx") or 16384),
    )
    titles = res.get("titles") or []
    print(f"[Novel Studio · Title Suggester] Generated {len(titles)} options.", flush=True)
    return titles


def save_novel(path: Path, novel: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(novel, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    print(f"[Novel Studio · Sync] Saved -> {path}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="0-Token Local LLM Novel Writer")
    parser.add_argument(
        "--mode",
        choices=[
            "outline",
            "full",
            "extend-outline",
            "write-batch",
            "fix-batch",
            "write-chapter",
            "polish-chapter",
            "continue-chapter",
            "rewrite-selection",
            "check-continuity",
            "check-plot-holes",
            "suggest-titles",
            "illustrate-chapter",
            "auto-relationships",
            "auto-characters",
        ],
        required=True,
    )
    parser.add_argument("--novel", required=True, help="Target novel JSON path (input/output)")
    parser.add_argument("--topic", default="", help="Novel premise / plot idea (for outline/full)")
    parser.add_argument("--genre", default="นิยายร่วมสมัย / ดราม่า")
    parser.add_argument("--pov", default="บุรุษที่ 3 (จำกัดมุมมองตัวเอก)")
    parser.add_argument("--tone", default="ละเมียดละไม อ่านลื่น ชวนติดตาม")
    parser.add_argument("--chapters", type=int, default=5, help="Target chapter count (for outline/full/extend-outline)")
    parser.add_argument("--count", type=int, default=5, help="Number of unwritten chapters to write (for write-batch)")
    parser.add_argument("--arc-title", default="", help="Arc name (for extend-outline)")
    parser.add_argument("--volume", type=int, default=1, help="Volume number (for extend-outline)")
    parser.add_argument("--length", choices=["short", "medium", "long"], default="medium")
    parser.add_argument("--chapter", type=int, default=1, help="1-based chapter number")
    parser.add_argument("--chapter-list", default="", help="Comma-separated 1-based chapter numbers (for fix-batch)")
    parser.add_argument("--instruction-file", default="", help="Path to text file containing instruction/report")
    parser.add_argument("--selection-file", default="", help="Path to text file containing selected passage")
    parser.add_argument("--result-file", default="", help="Path to write text result (rewrite-selection / check-continuity)")
    parser.add_argument("--instruction", default="", help="Optional extra writing/polishing instruction")
    parser.add_argument("--skills", default="", help="Comma-separated local skill folder IDs")
    parser.add_argument("--provider", choices=list(PROVIDER_DEFAULTS.keys()), default="ollama")
    parser.add_argument("--model", default=None, help="Local LLM model name")
    parser.add_argument("--host", default="", help="Local LLM endpoint URL")
    parser.add_argument("--api-key", default="", help="Optional API key for OpenAI-compatible servers")
    args = parser.parse_args()

    host = args.host.strip() or PROVIDER_DEFAULTS[args.provider]
    api_key = args.api_key or os.environ.get("NOVEL_LLM_API_KEY", "")
    try:
        model = choose_model(args.provider, host, args.model, api_key)
    except Exception as exc:
        print(f"ERROR: Cannot connect to {args.provider} at {host} ({exc}). กรุณาเปิด Local LLM Server ก่อนครับ", file=sys.stderr)
        return 1

    skill_addon = load_skill_addon(args.skills)
    novel_path = Path(args.novel)

    if args.mode in ("outline", "full"):
        if not args.topic.strip():
            print("ERROR: --topic is required for outline/full mode.", file=sys.stderr)
            return 1
        num_ch = max(1, min(50, args.chapters))
        novel = build_outline(
            args.provider, host, model, args.topic.strip(), args.genre, args.pov, args.tone, num_ch, skill_addon, api_key
        )
        save_novel(novel_path, novel)
        print(f"[Novel Studio] Saved Story Bible + {len(novel['chapters'])} chapter outline -> {novel_path}", flush=True)

        if args.mode == "full":
            for idx in range(len(novel["chapters"])):
                write_single_chapter(
                    args.provider, host, model, novel, idx, args.length, skill_addon, args.instruction, api_key
                )
                save_novel(novel_path, novel)
            total_chars = sum(c.get("char_count", 0) for c in novel["chapters"])
            print(f"[Novel Studio] ALL DONE! {len(novel['chapters'])} chapters, {total_chars:,} total chars saved -> {novel_path}", flush=True)
        return 0

    if not novel_path.exists():
        print(f"ERROR: Novel file not found: {novel_path}", file=sys.stderr)
        return 1

    novel = json.loads(novel_path.read_text(encoding="utf-8"))

    if args.mode == "extend-outline":
        add_n = max(1, min(30, args.chapters))
        extend_outline(
            args.provider, host, model, novel, add_n, args.arc_title, max(1, args.volume), args.instruction, skill_addon, api_key
        )
        save_novel(novel_path, novel)
        print(f"[Novel Studio] Saved extended novel ({len(novel.get('chapters', []))} chapters total) -> {novel_path}", flush=True)
        return 0

    if args.mode == "write-batch":
        chapters = novel.get("chapters") or []
        unwritten = [i for i, c in enumerate(chapters) if not (c.get("content") or "").strip()]
        if not unwritten:
            print("[Novel Studio] All chapters already have content! Add more chapters or extend the outline first.", flush=True)
            return 0
        batch = unwritten[: max(1, min(50, args.count))]
        print(f"[Novel Studio · Batch] Writing {len(batch)} unwritten chapter(s): {[i + 1 for i in batch]}...", flush=True)
        for idx in batch:
            write_single_chapter(
                args.provider, host, model, novel, idx, args.length, skill_addon, args.instruction, api_key
            )
            save_novel(novel_path, novel)
        print(f"[Novel Studio · Batch] Completed {len(batch)} chapter(s) -> {novel_path}", flush=True)
        return 0

    if args.mode == "fix-batch":
        chapters = novel.get("chapters") or []
        raw_inst = args.instruction
        if args.instruction_file and Path(args.instruction_file).exists():
            raw_inst = Path(args.instruction_file).read_text(encoding="utf-8").strip()
        if not raw_inst.strip():
            print("ERROR: No fix instruction/report provided for fix-batch.", file=sys.stderr)
            return 1

        target_nums: list[int] = []
        seen: set[int] = set()
        for part in (args.chapter_list or "").split(","):
            part = part.strip()
            if part.isdigit():
                n = int(part)
                if 1 <= n <= len(chapters) and n not in seen:
                    seen.add(n)
                    target_nums.append(n)
        if not target_nums:
            print("ERROR: No valid chapter numbers provided for fix-batch.", file=sys.stderr)
            return 1

        fixed_nums: list[int] = []
        failed_notes: list[str] = []
        total = len(target_nums)
        print(f"[Novel Studio · Batch Fix] Starting batch fix for {total} chapter(s): {target_nums}...", flush=True)
        for step, num in enumerate(target_nums, start=1):
            idx = num - 1
            ch = chapters[idx]
            before = (ch.get("content") or "").strip()
            if not before:
                msg = f"ตอนที่ {num} ({ch.get('title', '')}): ข้ามเพราะยังไม่มีเนื้อหา"
                print(f"[Novel Studio · Batch Fix] ({step}/{total}) ⚠️ {msg}", flush=True)
                failed_notes.append(msg)
                continue
            print(f"[Novel Studio · Batch Fix] ({step}/{total}) กำลังแก้ไขตอนที่ {num}: {ch.get('title', '')}...", flush=True)
            try:
                polish_single_chapter(
                    args.provider,
                    host,
                    model,
                    novel,
                    idx,
                    skill_addon,
                    "[FIX_ONLY] " + raw_inst,
                    api_key,
                )
                after = (ch.get("content") or "").strip()
                if after and after != before:
                    save_novel(novel_path, novel)
                    fixed_nums.append(num)
                    print(f"[Novel Studio · Batch Fix] ({step}/{total}) ✅ แก้ไขตอนที่ {num} สำเร็จ ({len(after):,} ตัวอักษร)", flush=True)
                else:
                    msg = f"ตอนที่ {num} ({ch.get('title', '')}): AI ไม่สามารถปรับแก้ได้ (เนื้อหาไม่เปลี่ยนแปลง)"
                    print(f"[Novel Studio · Batch Fix] ({step}/{total}) ⚠️ {msg}", flush=True)
                    failed_notes.append(msg)
            except Exception as exc:
                msg = f"ตอนที่ {num} ({ch.get('title', '')}): เกิดข้อผิดพลาด ({exc})"
                print(f"[Novel Studio · Batch Fix] ({step}/{total}) ❌ {msg}", flush=True)
                failed_notes.append(msg)

        print(
            f"[Novel Studio · Batch Fix] สรุปผล: แก้ไขสำเร็จ {len(fixed_nums)}/{total} ตอน"
            + (f" ({fixed_nums})" if fixed_nums else ""),
            flush=True,
        )
        if failed_notes:
            print("[Novel Studio · Batch Fix] ⚠️ รายการที่แก้ไม่สำเร็จ / ข้าม:", flush=True)
            for note in failed_notes:
                print(f"  - {note}", flush=True)
        return 0

    if args.mode == "check-plot-holes":
        report = check_novel_plot_holes(args.provider, host, model, novel, api_key)
        if args.result_file:
            Path(args.result_file).write_text(report, encoding="utf-8")
        return 0

    chapters = novel.get("chapters") or []
    ch_idx = args.chapter - 1
    if ch_idx < 0 or ch_idx >= len(chapters):
        print(f"ERROR: Chapter {args.chapter} out of range (1..{len(chapters)}).", file=sys.stderr)
        return 1

    if args.mode == "write-chapter":
        write_single_chapter(
            args.provider, host, model, novel, ch_idx, args.length, skill_addon, args.instruction, api_key
        )
    elif args.mode == "polish-chapter":
        polish_single_chapter(
            args.provider, host, model, novel, ch_idx, skill_addon, args.instruction, api_key
        )
    elif args.mode == "continue-chapter":
        continue_single_chapter(
            args.provider, host, model, novel, ch_idx, skill_addon, args.instruction, api_key
        )
    elif args.mode == "rewrite-selection":
        sel_text = Path(args.selection_file).read_text(encoding="utf-8") if args.selection_file else ""
        rewritten = rewrite_selection_passage(
            args.provider, host, model, novel, ch_idx, sel_text, skill_addon, args.instruction, api_key
        )
        if args.result_file:
            Path(args.result_file).write_text(rewritten, encoding="utf-8")
        return 0
    elif args.mode == "check-continuity":
        report = check_chapter_continuity(args.provider, host, model, novel, ch_idx, api_key)
        if args.result_file:
            Path(args.result_file).write_text(report, encoding="utf-8")
        return 0
    elif args.mode == "suggest-titles":
        titles = suggest_chapter_titles(args.provider, host, model, novel, ch_idx, api_key)
        if args.result_file:
            Path(args.result_file).write_text(json.dumps(titles, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    elif args.mode == "illustrate-chapter":
        svg = generate_chapter_illustration(args.provider, host, model, novel, ch_idx, api_key)
        if args.result_file:
            Path(args.result_file).write_text(svg, encoding="utf-8")
        return 0
    elif args.mode == "auto-relationships":
        auto_generate_relationships(args.provider, host, model, novel, api_key)
    elif args.mode == "auto-characters":
        auto_extract_characters(args.provider, host, model, novel, api_key)

    save_novel(novel_path, novel)
    print(f"[Novel Studio] Saved updated novel -> {novel_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
