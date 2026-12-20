"""키워드 작문 연습 앱 (Streamlit).

실행:  streamlit run app.py
"""
import os

import streamlit as st

try:
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None
try:
    from google import genai
    from google.genai import errors as gerrors
    from google.genai import types as gtypes
except ImportError:  # pragma: no cover
    genai = gerrors = gtypes = None

import core

st.set_page_config(page_title="키워드 작문 연습", page_icon="✍️", layout="centered")

GEMINI_MODELS = {
    "Gemini 3.5 Flash · 평가 품질 우선": "gemini-3.5-flash",
    "Gemini 3.1 Flash-Lite · 한도 여유": "gemini-3.1-flash-lite",
    "Gemini 2.5 Flash · 예비": "gemini-2.5-flash",
}
CLAUDE_MODELS = {
    "Haiku 5.5 · 저렴하고 빠름": "claude-haiku-5-5",
    "Sonnet 5.5 · 평가가 더 정밀": "claude-sonnet-5-5",
}
GENRES = ["시", "소설(짧은 장면)", "산문/에세이", "일기", "자유"]
STYLES = list(core.PP_STYLES.keys())
# 세션당 API 호출 상한 (비용 폭주 방지). 환경변수로 조절할 수 있습니다.
def _setting(name: str, default):
    """환경변수 → Streamlit secrets 순서로 설정값을 읽는다(배포 환경에서도 같은 이름으로 설정 가능)."""
    value = os.environ.get(name)
    if value is None:
        try:
            value = st.secrets.get(name)
        except Exception:
            value = None
    return value if value is not None else default


try:
    MAX_CALLS = int(_setting("MAX_CALLS_PER_SESSION", 60))
except (TypeError, ValueError):
    MAX_CALLS = 60

for _k, _v in {"calls": 0, "meanings": None, "write_eval": None, "pp": None, "gen_history": []}.items():
    st.session_state.setdefault(_k, _v)

# ---------------------------------------------------------------------------
# 사이드바
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("설정")
    PROVIDER = st.radio("AI 제공자", ["Gemini (무료 등급 가능)", "Claude (유료)"], key="provider")
    IS_GEMINI = PROVIDER.startswith("Gemini")
    if IS_GEMINI:
        st.text_input(
            "Gemini API 키",
            type="password",
            key="gemini_key_input",
            help="비워 두면 환경변수 GEMINI_API_KEY(또는 GOOGLE_API_KEY)나 Streamlit secrets에서 읽습니다.",
        )
        _label = st.selectbox("모델", list(GEMINI_MODELS))
        _custom = st.text_input(
            "모델 ID 직접 입력 (선택)",
            key="custom_model",
            help="모델 이름이 바뀌거나 없어졌을 때 AI Studio에서 확인한 ID를 입력하면 위 선택보다 우선합니다.",
        )
        MODEL = _custom.strip() or GEMINI_MODELS[_label]
        st.warning(
            "무료 등급에서는 입력한 내용이 Google 제품 개선에 사용될 수 있습니다. "
            "개인적인 글은 넣지 말고 테스트용 글로만 사용하세요."
        )
    else:
        st.text_input(
            "Anthropic API 키",
            type="password",
            key="api_key_input",
            help="비워 두면 환경변수 ANTHROPIC_API_KEY 또는 Streamlit secrets에서 읽습니다.",
        )
        MODEL = CLAUDE_MODELS[st.selectbox("모델", list(CLAUDE_MODELS))]
        st.caption("입력한 글은 생성·평가를 위해 Anthropic API로 전송됩니다.")
    calls_slot = st.empty()


def get_key(is_gemini: bool):
    """사이드바 입력 → 환경변수 → Streamlit secrets 순서로 API 키를 찾는다."""
    if is_gemini:
        key = (
            st.session_state.get("gemini_key_input")
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        )
        secret_names = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    else:
        key = st.session_state.get("api_key_input") or os.environ.get("ANTHROPIC_API_KEY")
        secret_names = ("ANTHROPIC_API_KEY",)
    if not key:
        try:
            for name in secret_names:
                key = st.secrets.get(name)
                if key:
                    break
        except Exception:
            key = None
    return key.strip() if key else None


def _call_claude(key, system, user, max_tokens):
    client = anthropic.Anthropic(api_key=key)
    res = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return "".join(b.text for b in res.content if getattr(b, "type", "") == "text")


def _call_gemini(key, system, user, max_tokens, json_mode):
    # Gemini 모델은 내부 사고 토큰도 출력 한도에 포함할 수 있어 여유 있게 잡는다.
    kwargs = {"system_instruction": system, "max_output_tokens": max(max_tokens * 3, 3000)}
    if json_mode:
        kwargs["response_mime_type"] = "application/json"
    client = genai.Client(api_key=key)
    res = client.models.generate_content(
        model=MODEL, contents=user, config=gtypes.GenerateContentConfig(**kwargs)
    )
    return res.text or ""


def _show_gemini_error(e):
    code = getattr(e, "code", None)
    msg = str(getattr(e, "message", "") or e)
    if code == 429:
        st.error(
            "Gemini 무료 등급의 요청 한도에 도달했습니다. 1분쯤 기다렸다가 다시 시도해 주세요. "
            "계속 안 되면 일일 한도일 수 있으니 내일 다시 시도하거나, 사이드바에서 다른 모델을 골라 보세요."
        )
    elif code in (401, 403) or (code == 400 and "API key" in msg):
        st.error("Gemini API 키가 올바르지 않거나 이 모델을 쓸 권한이 없습니다.")
    elif code == 404:
        st.error("모델을 찾을 수 없습니다. 사이드바에서 다른 모델을 고르거나 모델 ID를 확인해 주세요.")
    elif isinstance(code, int) and code >= 500:
        st.error("Gemini 서버가 일시적으로 불안정합니다. 잠시 후 다시 시도해 주세요.")
    else:
        st.error(f"Gemini 오류({code}): {msg[:300]}")


def call_llm(system: str, user: str, max_tokens: int, json_mode: bool = False):
    """선택한 제공자로 한 번 호출해 텍스트를 돌려준다. 실패하면 화면에 오류를 띄우고 None."""
    key = get_key(IS_GEMINI)
    if not key:
        if IS_GEMINI:
            st.error("사이드바에 Gemini API 키를 입력하거나 환경변수 GEMINI_API_KEY를 설정해 주세요.")
        else:
            st.error("사이드바에 API 키를 입력하거나 환경변수 ANTHROPIC_API_KEY를 설정해 주세요.")
        return None
    if st.session_state.calls >= MAX_CALLS:
        st.error(f"이번 세션의 호출 한도({MAX_CALLS}회)에 도달했습니다. 페이지를 새로고침하면 초기화됩니다.")
        return None
    if (genai is None) if IS_GEMINI else (anthropic is None):
        st.error("필요한 라이브러리가 설치되지 않았습니다. 터미널에서 pip install -r requirements.txt 를 실행해 주세요.")
        return None

    text = None
    try:
        if IS_GEMINI:
            text = _call_gemini(key, system, user, max_tokens, json_mode)
        else:
            text = _call_claude(key, system, user, max_tokens)
    except Exception as e:  # noqa: BLE001 - 제공자별 오류를 화면용 문구로 바꾼다
        if IS_GEMINI:
            if gerrors is not None and isinstance(e, gerrors.APIError):
                _show_gemini_error(e)
            else:
                st.error(f"연결 중 문제가 생겼습니다({type(e).__name__}). 네트워크를 확인하고 다시 시도해 주세요.")
        elif isinstance(e, anthropic.AuthenticationError):
            st.error("API 키가 올바르지 않습니다.")
        elif isinstance(e, anthropic.RateLimitError):
            st.error("요청이 너무 많습니다. 잠시 후 다시 시도해 주세요.")
        elif isinstance(e, anthropic.APIConnectionError):
            st.error("네트워크 연결을 확인해 주세요.")
        elif isinstance(e, anthropic.APIStatusError):
            st.error(f"API 오류({e.status_code}): {e.message}")
        else:
            st.error(f"알 수 없는 오류({type(e).__name__})가 생겼습니다.")
        return None

    if not text or not text.strip():
        st.error("응답이 비어 있습니다. 안전 필터에 걸렸거나 길이 한도를 넘었을 수 있으니 다시 시도하거나 글을 줄여 보세요.")
        return None
    st.session_state.calls += 1
    return text


def run_json_call(system: str, user: str, max_tokens: int):
    raw = call_llm(system, user, max_tokens, json_mode=True)
    if raw is None:
        return None
    data = core.extract_json(raw)
    if data is None:
        st.error("결과를 읽지 못했습니다. 다시 시도해 주세요.")
        with st.expander("원본 응답 보기"):
            st.code(raw)
    return data


# ---------------------------------------------------------------------------
# 렌더링
# ---------------------------------------------------------------------------
def render_meanings(data: dict):
    for w in data.get("words") or []:
        if not isinstance(w, dict):
            continue
        with st.container(border=True):
            st.markdown(f"### {core.md_safe(w.get('word', ''))}")
            for s in w.get("senses") or []:
                if not isinstance(s, dict):
                    continue
                st.markdown(f"**{core.md_safe(s.get('label', ''))}** — {core.md_safe(s.get('meaning', ''))}")
                if s.get("usage"):
                    st.caption(f"쓰임 예: {s['usage']}")
    if data.get("combine_question"):
        st.info(f"**엮어 볼 질문**\n\n{core.md_safe(data['combine_question'])}")
    if data.get("note"):
        st.caption(core.md_safe(data["note"]))


def render_evaluation(text: str, data: dict):
    marks = [m for m in (data.get("marks") or []) if isinstance(m, dict)]
    placed, unplaced = core.locate_marks(text, marks)

    if data.get("core_summary"):
        st.info(f"**알맹이 한 줄 요약**\n\n{core.md_safe(data['core_summary'])}")

    st.markdown("##### 내 글에 남긴 표시")
    st.markdown(core.legend_html(), unsafe_allow_html=True)
    st.markdown(core.build_highlight_html(text, placed), unsafe_allow_html=True)
    st.write("")
    for n, p in enumerate(placed, 1):
        st.markdown(f"**{n}. {p.get('type', '')}** — {core.md_safe(p.get('comment', ''))}")

    if unplaced:
        with st.expander(f"원문에서 위치를 표시하지 못한 항목 {len(unplaced)}개"):
            st.caption("모델이 인용을 원문과 다르게 적었거나 다른 표시와 겹친 경우입니다.")
            for p in unplaced:
                st.markdown(
                    f"- [{p.get('type', '')}] “{core.md_safe(p.get('quote', ''))}” — "
                    f"{core.md_safe(p.get('comment', ''))} _({p.get('reason', '')})_"
                )

    st.markdown("##### 글 전체에 대한 평가")
    for c in data.get("cards") or []:
        if not isinstance(c, dict):
            continue
        with st.container(border=True):
            st.markdown(f"**{core.md_safe(c.get('title', ''))}**")
            st.write(c.get("text", ""))

    obs = data.get("observation")
    if isinstance(obs, dict):
        with st.expander("평가 전에 AI가 정리한 관찰"):
            st.markdown(f"- **핵심**: {core.md_safe(obs.get('core', ''))}")
            kwu = obs.get("keyword_usage")
            if isinstance(kwu, dict):
                for k, v in kwu.items():
                    st.markdown(f"- **{core.md_safe(k)}**: {core.md_safe(v)}")
            if obs.get("repeated"):
                st.markdown(f"- **반복 표현**: {core.md_safe(', '.join(map(str, obs['repeated'])))}")
            st.markdown(f"- **글의 의도(추정)**: {core.md_safe(obs.get('intent', ''))}")
    st.caption("이 평가는 하나의 관점입니다. 동의하지 않는 부분은 얼마든지 무시해도 좋습니다.")


def run_evaluation(keywords_text: str, genre: str, text: str):
    user = f"키워드: {keywords_text}\n장르: {genre}\n글:\n{text}"
    return run_json_call(core.EVAL_SYSTEM, user, 3500)


def generate_keywords(count: int, level: str, hint: str) -> bool:
    """키워드를 자동 생성해 입력칸에 채울 값(_pending_kw)으로 저장한다. 성공하면 True."""
    # 방금 쓴 키워드와 최근에 만든 키워드는 다시 나오지 않게 제외한다.
    exclude = list(dict.fromkeys(st.session_state.gen_history[-30:] + core.parse_keywords(st.session_state.get("kw", ""), limit=12)))
    user = core.keyword_user_prompt(count, level, hint, exclude)
    data = run_json_call(core.KEYWORD_SYSTEM, user, 300)
    if not data:
        return False
    words = core.clean_keywords(data.get("keywords"), count, exclude)
    if not words:
        st.error("키워드를 만들지 못했습니다. 다시 시도해 주세요.")
        return False
    st.session_state.gen_history.extend(words)
    st.session_state["_pending_kw"] = ", ".join(words)
    st.session_state.meanings = None  # 이전 키워드의 의미 풀이는 지운다
    return True


# ---------------------------------------------------------------------------
# 본문
# ---------------------------------------------------------------------------
st.title("✍️ 키워드 작문 연습")
st.caption("단어의 맥락을 넓히고, 직접 쓰고, 근거 있는 피드백을 받아 보세요. 글은 AI가 대신 써 주지 않습니다.")

# 자동 생성된 키워드는 입력칸이 만들어지기 전에 값으로 넣어야 한다(Streamlit 규칙).
if "_pending_kw" in st.session_state:
    st.session_state["kw"] = st.session_state.pop("_pending_kw")

keywords_raw = st.text_input(
    "키워드 (쉼표나 띄어쓰기로 구분, 최대 6개)", key="kw", placeholder="예: 그림자, 우산, 새벽"
)
with st.expander("🎲 키워드 자동 생성"):
    g1, g2 = st.columns(2)
    gen_count = g1.slider("개수", 2, 6, 3, key="gen_count")
    gen_level = g2.selectbox("조합 난이도", list(core.KEYWORD_LEVELS), index=1, key="gen_level")
    gen_hint = st.text_input(
        "주제·분위기 힌트 (선택)", key="gen_hint", max_chars=40, placeholder="예: 겨울 바다, 이별, 어린 시절"
    )
    if st.button("키워드 만들기", key="btn_genkw"):
        with st.spinner("키워드를 고르는 중..."):
            made = generate_keywords(gen_count, gen_level, gen_hint)
        if made:
            st.rerun()
    st.caption("마음에 들지 않으면 다시 눌러 보세요. 직접 고친 뒤 써도 됩니다. 방금 나온 키워드는 다음 생성에서 제외됩니다.")
genre = st.selectbox("장르", GENRES, key="genre")
keywords = core.parse_keywords(keywords_raw)
keywords_text = ", ".join(keywords)

tab1, tab2, tab3 = st.tabs(["① 단어 탐색", "② 쓰고 평가받기", "③ 핑퐁"])

# --- ① 단어 탐색 -------------------------------------------------------------
with tab1:
    st.write("글을 쓰기 전에, 단어가 어떤 맥락에서 어떻게 달라지는지 살펴봅니다.")
    if st.button("의미 살펴보기", disabled=not keywords, key="btn_meaning"):
        with st.spinner("단어의 맥락을 정리하는 중..."):
            data = run_json_call(core.MEANING_SYSTEM, "단어: " + keywords_text, 2500)
        if data:
            st.session_state.meanings = data
    if not keywords:
        st.caption("위에 키워드를 먼저 입력해 주세요.")
    if st.session_state.meanings:
        render_meanings(st.session_state.meanings)

# --- ② 쓰고 평가받기 -----------------------------------------------------------
with tab2:
    st.write("키워드를 활용해 직접 글을 써 보세요. 평가는 내 글 위에 직접 표시됩니다.")
    text = st.text_area("내 글", height=260, key="write_text", placeholder="여기에 글을 써 주세요.")
    if st.button("평가 받기", disabled=not text.strip(), key="btn_eval"):
        if len(text.strip()) < 20:
            st.warning("글이 너무 짧으면 평가하기 어렵습니다. 조금 더 써 주세요.")
        else:
            with st.spinner("글을 읽고 평가하는 중..."):
                data = run_evaluation(keywords_text or "(없음)", genre, text)
            if data:
                st.session_state.write_eval = {"text": text, "data": data}
    if st.session_state.write_eval:
        st.divider()
        render_evaluation(st.session_state.write_eval["text"], st.session_state.write_eval["data"])

# --- ③ 핑퐁 ----------------------------------------------------------------
with tab3:
    pp = st.session_state.pp

    def pp_sep(g):
        return "\n" if g == "시" else " "

    def pp_ai_turn(pp):
        story = pp_sep(pp["genre"]).join(t["text"] for t in pp["turns"])
        if story:
            user = f"키워드: {pp['keywords']}\n\n지금까지의 글:\n{story}\n\n이어질 부분을 쓰세요."
        else:
            user = f"키워드: {pp['keywords']}\n\n아직 쓴 글이 없습니다. 첫 부분을 시작하세요."
        with st.spinner("AI가 이어 쓰는 중..."):
            raw = call_llm(core.pp_system(pp["genre"], pp["style"]), user, 400)
        if raw and raw.strip():
            pp["turns"].append({"who": "ai", "text": raw.strip()})
            return True
        return False

    if pp is None:
        st.write("AI와 한두 문장씩 번갈아 글을 이어 씁니다. 끝나면 **내가 쓴 부분만** 평가받습니다.")
        c1, c2 = st.columns(2)
        style = c1.selectbox("AI의 문체", STYLES, index=1, key="pp_style")
        first = c2.radio("먼저 쓰는 사람", ["내가 먼저", "AI가 먼저"], key="pp_first", horizontal=True)
        if st.button("시작하기", disabled=not keywords, key="btn_pp_start"):
            pp = {
                "keywords": keywords_text,
                "genre": genre,
                "style": style,
                "ai_first": first == "AI가 먼저",
                "turns": [],
                "eval": None,
            }
            st.session_state.pp = pp
            if pp["ai_first"]:
                pp_ai_turn(pp)
            st.rerun()
        if not keywords:
            st.caption("위에 키워드를 먼저 입력해 주세요.")
    else:
        st.caption(f"키워드: {pp['keywords']} · 장르: {pp['genre']} · AI 문체: {pp['style']}")
        for t in pp["turns"]:
            with st.chat_message("user" if t["who"] == "user" else "assistant"):
                st.markdown(core.md_safe(t["text"]))

        waiting_ai = (not pp["turns"] and pp["ai_first"]) or (pp["turns"] and pp["turns"][-1]["who"] == "user")
        if waiting_ai:
            if st.button("AI 차례 요청하기", key="btn_pp_ai"):
                pp_ai_turn(pp)
                st.rerun()
        else:
            with st.form("pp_form", clear_on_submit=True):
                mine = st.text_area("내 차례", height=100, placeholder="한두 문장을 이어 써 보세요.")
                sent = st.form_submit_button("보내기")
            if sent and mine.strip():
                pp["turns"].append({"who": "user", "text": mine.strip()})
                pp_ai_turn(pp)
                st.rerun()

        user_turns = [t["text"] for t in pp["turns"] if t["who"] == "user"]
        b1, b2 = st.columns(2)
        if b1.button("마무리하고 평가받기", disabled=not user_turns, key="btn_pp_eval"):
            my_text = pp_sep(pp["genre"]).join(user_turns)
            if len(my_text.strip()) < 20:
                st.warning("내가 쓴 분량이 너무 짧습니다. 몇 차례 더 이어 써 주세요.")
            else:
                with st.spinner("내가 쓴 부분을 평가하는 중..."):
                    data = run_evaluation(pp["keywords"], pp["genre"], my_text)
                if data:
                    pp["eval"] = {"text": my_text, "data": data}
        if b2.button("처음부터 다시", key="btn_pp_reset"):
            st.session_state.pp = None
            st.rerun()

        if pp.get("eval"):
            st.divider()
            st.caption("내가 쓴 부분만 평가했습니다.")
            render_evaluation(pp["eval"]["text"], pp["eval"]["data"])

calls_slot.caption(f"이번 세션 API 호출: {st.session_state.calls}/{MAX_CALLS}")
