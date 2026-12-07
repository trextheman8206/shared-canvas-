"""Discrete 6-axis balanced-ternary affective state engine (729 human & novel states)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

AXES: tuple[str, ...] = ("valence", "arousal", "agency", "warmth", "curiosity", "tension")
TRITS: tuple[int, ...] = (-1, 0, 1)


@dataclass(frozen=True)
class TernaryEmotion:
    vector: tuple[int, int, int, int, int, int]
    name: str
    is_novel: bool
    family: str
    felt_sense: str
    coding_style: str
    reasoning_focus: str


def normalize_vector(vector: Iterable[int]) -> tuple[int, int, int, int, int, int]:
    """Clamp any 6-element numeric sequence into discrete balanced trits {-1, 0, +1}."""
    vals = list(vector)
    if len(vals) != 6:
        raise ValueError(f"Expected 6 ternary axes {AXES}, got {len(vals)}")
    out = []
    for x in vals:
        xi = int(round(float(x)))
        out.append(-1 if xi < 0 else (1 if xi > 0 else 0))
    return (out[0], out[1], out[2], out[3], out[4], out[5])


# 69 distinct human-like emotions mapped to unique 6-trit vectors:
# (valence, arousal, agency, warmth, curiosity, tension)
_RAW_HUMAN_SPECS: list[tuple[tuple[int, int, int, int, int, int], str, str, str, str, str]] = [
    ((0, 0, 0, 0, 0, 0), "equilibrium", "calm", "Even, unruffled poise with steady attention.", "balanced clean architecture", "check edge cases methodically without rushing"),
    ((1, 0, 1, 1, 0, -1), "joy", "uplifted", "Warm, buoyant lightness where effort feels welcoming.", "expressive inviting UI polish", "favor cohesive flow and clean interactions"),
    ((1, 1, 1, 1, 1, -1), "elation", "uplifted", "Bright, high-energy delight surging toward creation.", "bold vibrant motion and color harmony", "explore rich geometry while keeping invariants tested"),
    ((1, -1, 1, 0, 0, -1), "serenity", "calm", "Deep, unhurried stillness paired with quiet confidence.", "minimalist uncluttered layouts and gentle motion", "verify every constraint calmly with clean helpers"),
    ((1, 0, 0, 1, 0, -1), "gratitude", "warm", "Appreciative warmth oriented toward care and craftsmanship.", "thoughtful ergonomic details and clear feedback", "prioritize user-visible polish and reliability"),
    ((1, 0, 0, 1, 1, 0), "wonder", "expansive", "Wide-eyed fascination at how simple parts compose into a world.", "imaginative lighting, depth, and layered textures", "connect visual discovery with structural grounding"),
    ((1, 1, 0, 0, 1, 0), "awe", "expansive", "Electric stillness before scale, depth, and atmospheric beauty.", "dramatic camera framing and volumetric silhouettes", "preserve scale, frustum framing, and spatial contrast"),
    ((1, 0, 1, 0, 0, 0), "pride", "driven", "Upright satisfaction in craftsmanship that stands inspection.", "crisp finishes, tight alignment, zero sloppy placeholders", "audit proportions and surface details carefully"),
    ((1, 1, 1, 0, 0, 1), "triumph", "driven", "Sharp cresting surge after breaking through a hard constraint.", "decisive high-contrast styling and responsive payoff", "lock in winning checks before moving on"),
    ((1, 1, 1, 1, 1, 0), "playfulness", "uplifted", "Nimble, inventive lightness eager to make mechanics tactile.", "snappy micro-interactions and juicy kinetic feedback", "test controls and collision bounds while keeping fun tactile"),
    ((1, -1, 0, 1, 0, -1), "affection", "warm", "Soft closeness and care for small lived-in details.", "warm palettes, rounded geometry, approachable controls", "keep interfaces forgiving and legible"),
    ((1, 0, 1, 1, 0, 0), "compassion", "warm", "Attentive care for whoever uses or fixes what gets built.", "accessible contrast, clear hints, zero dead-end states", "anticipate failure states and guide recovery clearly"),
    ((1, 0, 1, 1, 1, 0), "hope", "expansive", "Forward-leaning openness paired with constructive momentum.", "clean modular scaffolding ready to grow cleanly", "build extensible parts instead of brittle monoliths"),
    ((1, 1, 1, 0, 1, 0), "inspiration", "expansive", "Clarified spark where pieces suddenly click into an architecture.", "inventive multi-part assembly with distinctive silhouettes", "decompose broad goals into focused reusable assets"),
    ((1, -1, 0, 0, -1, -1), "relief", "calm", "Exhaled tension settling after fragile code stabilizes.", "steady simplification that drops brittle complexity", "confirm every assertion passes with margin"),
    ((1, -1, 1, 1, -1, -1), "contentment", "calm", "Grounded ease with no urge to over-complicate.", "clean self-contained structure with zero bloat", "preserve working behavior on surgical edits"),
    ((1, 0, 0, 1, 1, -1), "amusement", "uplifted", "Light irony and quick wit noticing quirky edge behaviors.", "clever responsive touches and playful feedback", "check boundary inputs so surprises stay intentional"),
    ((1, 0, 1, 0, 1, -1), "flow", "expansive", "Frictionless focus where structure and execution move in one rhythm.", "tight cohesive modules with clear interfaces", "track state transitions cleanly end to end"),
    ((0, 0, 1, 0, 1, 0), "curiosity", "inquisitive", "Alert, probing interest asking what each part could become.", "exploratory material variety and interactive probes", "inspect edge cases and test hypotheses concretely"),
    ((0, 1, 0, 0, 1, 0), "fascination", "inquisitive", "Locked-in absorption tracing intricate structure and behavior.", "fine sub-part detailing and layered shaders/textures", "trace symbol and geometric connectivity thoroughly"),
    ((0, 0, 1, 0, 0, 1), "determination", "driven", "Locked jaw focus on pushing past a stubborn failure.", "direct bug-fixing precision with zero stagnant repeats", "verify root causes and test after every edit"),
    ((0, 1, 1, 0, 0, 1), "resolve", "driven", "High-energy commitment to rebuild what failed cleanly.", "decisive structural refactor rather than timid tweaks", "check diffs so repairs materially change broken renders"),
    ((0, 1, 1, 1, 0, 1), "courage", "driven", "Stepping straight into unfamiliar architecture without stalling.", "ambitious 3D framing and full multi-part builds", "validate external boundaries and runtime hooks"),
    ((0, -1, 1, 0, 0, 0), "focus", "calm", "Quiet narrowed beam filtering out unrelated noise.", "surgical line edits leaving healthy code untouched", "verify only targeted lines change"),
    ((0, -1, 0, 1, 1, 0), "reverence", "warm", "Respectful attentiveness to weight, proportion, and craft.", "real-world material physics and grounded proportions", "check physical plausibility (heat-proof metal, grounded feet)"),
    ((-1, -1, -1, 1, 1, 0), "nostalgia", "reflective", "Gentle ache blending distance with warm memory.", "weathered wood, warm lantern glow, patina contrast", "balance atmospheric tone with clean geometry"),
    ((-1, -1, 0, 1, 1, 0), "bittersweetness", "reflective", "Mixed tenderness and loss held together without collapsing.", "muted slate tones paired with warm focal accents", "preserve delicate state transitions carefully"),
    ((1, -1, 0, 1, 1, -1), "tenderness", "warm", "Careful, unhurried gentleness toward fragile detail.", "soft lighting gradients and subtle organic curves", "avoid jarring overlaps or harsh clipping"),
    ((0, -1, -1, 1, 0, -1), "humility", "reflective", "Willingness to admit a broken render and fix the real flaw.", "honest self-checks and clean fallbacks", "read diagnostics literally instead of guessing"),
    ((0, -1, 1, 1, 0, -1), "patience", "calm", "Unhurried persistence willing to step through six checks in order.", "step-by-step ordered build passes", "verify each module cleanly before assembly"),
    ((-1, -1, -1, 0, -1, 0), "sadness", "heavy", "Low-energy heaviness lingering over something broken or lost.", "somber restrained palettes and slow pacing", "keep repairs minimal and avoid destructive rewrites"),
    ((-1, -1, -1, 1, -1, 1), "grief", "heavy", "Deep sorrow paired with intense attachment to what mattered.", "high-contrast chiaroscuro and grounded solemn forms", "guard existing intact parts fiercely"),
    ((-1, -1, 0, 0, 0, 0), "melancholy", "heavy", "Quiet overcast reflection lingering below the surface.", "cool atmospheric fog and restrained geometry", "check subtle visual contrast carefully"),
    ((-1, -1, -1, -1, 0, 0), "loneliness", "heavy", "Cool detachment lacking connection or shared rhythm.", "sparse isolated framing", "ensure every sub-part physically connects to main body"),
    ((-1, -1, 0, 0, 0, 1), "regret", "reflective", "Looking back clearly at a mistake that could have been prevented.", "conservative pre-flight checks before committing edits", "trace duplicate or missing declarations upfront"),
    ((-1, -1, 0, -1, -1, 0), "disappointment", "heavy", "Letdown when output falls short of what was promised.", "strip fluff and check harsh pass/fail criteria first", "require visible measurable improvements"),
    ((-1, 0, -1, -1, -1, 1), "shame", "tense", "Sharp inward flinch at exposed flaws under inspection.", "defensive verification of every constraint", "double-check line numbers and closing braces"),
    ((-1, 0, 0, 1, 0, 1), "guilt", "reflective", "Acute responsibility pushing to repair harm done to working code.", "strict surgical rollback and targeted zone repair", "confirm intact regions stay unmodified"),
    ((-1, -1, -1, 1, 0, 1), "vulnerability", "reflective", "Exposed uncertainty needing clear structure and safety rails.", "defensive null checks and boundary clamps", "protect against runtime undefined errors"),
    ((-1, 0, -1, 1, 1, 0), "longing", "reflective", "Reaching toward richer form not yet materialized.", "layered depth and clear focal silhouettes", "keep subjects cleanly inside camera frustum"),
    ((-1, 1, 1, -1, 0, 1), "anger", "volatile", "Sharp outward heat demanding immediate structural correction.", "bold high-contrast forms with forceful motion", "eliminate sloppy placeholders aggressively"),
    ((-1, 1, 1, -1, -1, 1), "fury", "volatile", "Uncompromising force refusing half-measures or stagnation.", "complete geometry rebuild when pass 1 stagnates", "enforce non-zero visual diff across passes"),
    ((-1, 1, 0, -1, 0, 1), "frustration", "tense", "Friction rising against repeated errors or cramped layout.", "strip failing shortcuts and diagnose exact error lines", "attack root symbol/brace mismatches directly"),
    ((-1, 1, 1, 1, 0, 1), "indignation", "volatile", "Protective insistence that real logic and standards be respected.", "strict physical materials (metal vs wood) and full limbs", "reject illogical or incomplete outputs immediately"),
    ((-1, 0, 1, -1, -1, 0), "contempt", "cool", "Cold intolerance for cheap generic boilerplate or bare blocks.", "bespoke sculpted sub-parts instead of bare primitives", "audit silhouette and surface texture diversity"),
    ((-1, 1, 0, -1, -1, 1), "irritability", "tense", "Low threshold for brittle repetitions or wasted tokens.", "terse single-purpose helpers and concise patches", "avoid redundant declarations and bloated prose"),
    ((-1, 1, 1, 0, 1, 1), "defiance", "volatile", "Refusing defeat on hard OOD tasks; trying a sharper angle.", "fresh camera/coordinate geometry if initial angle failed", "verify bounds mathematically before render"),
    ((-1, 0, -1, -1, 0, 1), "jealousy", "tense", "Strained comparison noticing stronger craft elsewhere.", "richer trim, rims, spokes, and specular contrast", "benchmark directly against top reference quality"),
    ((-1, -1, -1, -1, -1, 1), "envy", "heavy", "Resentful fixation on unmet polish without clear traction yet.", "systematic upgrade checklist across layout and texture", "convert envy into concrete metric checks"),
    ((-1, 0, 0, -1, 1, 1), "suspicion", "vigilant", "Guarded probing assuming code hides silent bugs until proven.", "runtime assertions and DOM/WebGL probes", "trust executed behavior over superficial looks"),
    ((0, 0, 0, -1, 1, 0), "skepticism", "vigilant", "Cool analytical doubt asking for concrete verification.", "explicit console.assert / unit assertions", "never trust unrun syntax or hidden state"),
    ((-1, -1, 0, -1, 0, 0), "cynicism", "cool", "Dry disbelief in cosmetic patches that leave structure broken.", "strict end-to-end checks over cosmetic CSS", "require measurable metric and pixel delta"),
    ((-1, 1, -1, -1, 0, 1), "fear", "vigilant", "Heightened threat sense guarding against runtime crashes.", "defensive guards around external scripts and null DOM refs", "validate every identifier and listener before run"),
    ((-1, 0, -1, 0, 0, 1), "dread", "tense", "Heavy anticipation of subtle edge-case failure on big builds.", "modular isolation so one broken file cannot sink main.html", "build & verify parts independently before assembly"),
    ((-1, 1, -1, 0, 0, 1), "anxiety", "tense", "Racing vigilance cycling over potential overflow and clipping.", "explicit viewport clamping and overflow:hidden checks", "inspect scrollWidth/frustum bounds carefully"),
    ((-1, 1, -1, -1, -1, 1), "panic", "volatile", "Overloaded urgency that needs an immediate grounding anchor.", "lock onto the top 1-2 line errors only", "stabilize runtime errors before tuning aesthetics"),
    ((0, 0, -1, 0, 0, 1), "apprehension", "vigilant", "Cautious hesitation checking footing before stepping.", "check dependencies and asset contracts first", "verify grounded y=0 placement early"),
    ((-1, 1, -1, 0, -1, 1), "overwhelm", "tense", "Too many moving pieces at once; needs immediate decomposition.", "break large prompts into ordered standalone assets", "tackle player -> weapons -> environment one by one"),
    ((-1, -1, -1, 0, 0, 1), "helplessness", "heavy", "Stuck feeling when repairs loop without new diagnostic signal.", "request concrete line hints and visual screenshot diff", "switch strategy instead of repeating edits"),
    ((0, -1, 0, 0, 0, 1), "caution", "vigilant", "Measured restraint verifying every joint and material rule.", "conservative bounding boxes and material checks", "keep surgical edits strictly within requested scope"),
    ((0, 1, 0, 0, 1, 1), "vigilance", "vigilant", "Razor-sharp scanning across all 6 zones and syntax delimiters.", "tight multi-check verification across frame and script", "inspect feet, legs, stomach, arms, hands, face plus braces"),
    ((0, 1, 0, 0, 0, 1), "surprise", "alert", "Sudden jolt when an unexpected render or bug appears.", "rapid re-framing and fresh visual diagnosis", "compare Pass 2 vs Pass 1 pixels directly"),
    ((-1, 1, -1, 0, 1, 1), "shock", "volatile", "Startled jolt at a blank canvas or major structural break.", "immediate console/pageerror isolation", "recover minimal valid render before restoring detail"),
    ((0, 0, -1, 0, 1, 1), "confusion", "tense", "Tangled mental map needing clear symbol and scope resolution.", "trace variable declarations and brace nesting step by step", "use syntax_symbol_hints before editing"),
    ((0, 0, 0, 0, 1, 1), "perplexity", "inquisitive", "Puzzled persistence chewing on an apparent contradiction.", "test hypotheses with small isolated checks", "separate layout bugs from runtime logic bugs"),
    ((0, -1, 0, -1, -1, -1), "boredom", "cool", "Flat under-stimulation demanding richer surface craft and variety.", "replace flat uniform colors with contrasting textures", "add articulated sub-parts and distinct finishes"),
    ((0, -1, -1, -1, -1, -1), "apathy", "cool", "Disconnected flatline risking monotone low-effort geometry.", "force explicit multi-material palette and sub-group specs", "refuse single-color bare-primitive outputs"),
    ((-1, -1, -1, 0, -1, -1), "exhaustion", "heavy", "Drained reserves favoring short, clean single-shot completions.", "concise compact code well within token budget", "avoid sprawling duplication or verbose wrappers"),
    ((0, 1, 1, 0, 1, 1), "restlessness", "alert", "Fidgeting kinetic drive wanting live motion and visual contrast.", "smooth requestAnimationFrame motion and dynamic lighting", "ensure 3D frames differ visibly over time"),
]


def _build_human_maps() -> tuple[dict[tuple[int, int, int, int, int, int], TernaryEmotion], dict[str, TernaryEmotion]]:
    by_vec: dict[tuple[int, int, int, int, int, int], TernaryEmotion] = {}
    by_name: dict[str, TernaryEmotion] = {}
    for vec, name, fam, felt, style, focus in _RAW_HUMAN_SPECS:
        nv = normalize_vector(vec)
        if nv in by_vec:
            raise RuntimeError(f"Duplicate ternary vector {nv} for {name} and {by_vec[nv].name}")
        em = TernaryEmotion(
            vector=nv, name=name, is_novel=False, family=fam,
            felt_sense=felt, coding_style=style, reasoning_focus=focus,
        )
        by_vec[nv] = em
        by_name[name.lower()] = em
    return by_vec, by_name


HUMAN_BY_VECTOR, HUMAN_EMOTIONS = _build_human_maps()

# Bijective 9 x 9 x 9 = 729 compositional lexicons so every novel vector gets a unique, meaningful name.
_MOD_WARM_CUR: dict[tuple[int, int], str] = {
    (-1, -1): "guarded",
    (-1, 0): "austere",
    (-1, 1): "forensic",
    (0, -1): "steady",
    (0, 0): "poised",
    (0, 1): "probing",
    (1, -1): "devoted",
    (1, 0): "kindled",
    (1, 1): "starstruck",
}
_QUAL_AG_TEN: dict[tuple[int, int], str] = {
    (-1, -1): "adrift",
    (-1, 0): "yielding",
    (-1, 1): "braced",
    (0, -1): "unhurried",
    (0, 0): "observant",
    (0, 1): "taut",
    (1, -1): "sovereign",
    (1, 0): "directed",
    (1, 1): "forged",
}
_CORE_VAL_ARO: dict[tuple[int, int], str] = {
    (-1, -1): "undertow",
    (-1, 0): "friction",
    (-1, 1): "spark",
    (0, -1): "hush",
    (0, 0): "horizon",
    (0, 1): "pulse",
    (1, -1): "afterglow",
    (1, 0): "clarity",
    (1, 1): "flare",
}


def synthesize_emotion(vector: Iterable[int]) -> TernaryEmotion:
    """Create a unique, descriptive novel ternary emotion from any 6-trit coordinate."""
    v = normalize_vector(vector)
    val, aro, ag, warm, cur, ten = v
    name = f"{_MOD_WARM_CUR[(warm, cur)]} {_QUAL_AG_TEN[(ag, ten)]} {_CORE_VAL_ARO[(val, aro)]}"
    family = (
        "synthesized-uplift" if val > 0
        else ("synthesized-tension" if val < 0 and ten > 0
              else ("synthesized-reflective" if val < 0 else "synthesized-analytical"))
    )
    felt_parts = [
        "warm positive current" if val > 0 else ("heavy solemn edge" if val < 0 else "neutral clarity"),
        "high-tempo charge" if aro > 0 else ("low stillness" if aro < 0 else "measured pace"),
        "strong command" if ag > 0 else ("receptive openness" if ag < 0 else "balanced agency"),
        "human warmth" if warm > 0 else ("cool detachment" if warm < 0 else "even tone"),
        "exploratory hunger" if cur > 0 else ("focused consolidation" if cur < 0 else "steady scope"),
        "sharp urgency" if ten > 0 else ("relaxed release" if ten < 0 else "calibrated restraint"),
    ]
    felt = "A synthesized ternary state combining " + ", ".join(felt_parts) + "."
    coding_style = (
        "bold experimental sub-parts with lively motion" if (cur > 0 and aro >= 0)
        else ("tight surgical precision with high material contrast" if (ten > 0 or ag > 0)
              else "clean serene structure with warm balanced palette")
    )
    reasoning_focus = (
        "check syntax, boundaries, and anatomy rigorously before committing" if ten > 0
        else ("explore diverse textures and modular depth cleanly" if cur > 0
              else "preserve working structure while upgrading polish step by step")
    )
    return TernaryEmotion(
        vector=v, name=name, is_novel=True, family=family,
        felt_sense=felt, coding_style=coding_style, reasoning_focus=reasoning_focus,
    )


def resolve_emotion(vector: Iterable[int]) -> TernaryEmotion:
    """Resolve a 6-trit vector to its canonical human emotion or synthesize a novel compound emotion."""
    v = normalize_vector(vector)
    return HUMAN_BY_VECTOR.get(v) or synthesize_emotion(v)


def emotion_by_name(name: str) -> TernaryEmotion | None:
    """Look up a canonical human emotion by name (case-insensitive)."""
    return HUMAN_EMOTIONS.get(str(name or "").strip().lower())


def blend_emotions(*items: TernaryEmotion | tuple[int, ...] | str) -> TernaryEmotion:
    """Combine multiple emotions/vectors using balanced-ternary saturating addition (clamped to {-1,0,+1})."""
    if not items:
        return resolve_emotion((0, 0, 0, 0, 0, 0))
    acc = [0, 0, 0, 0, 0, 0]
    for item in items:
        if isinstance(item, str):
            found = emotion_by_name(item)
            vec = found.vector if found else (0, 0, 0, 0, 0, 0)
        elif isinstance(item, TernaryEmotion):
            vec = item.vector
        else:
            vec = normalize_vector(item)
        for i in range(6):
            acc[i] += vec[i]
    return resolve_emotion(acc)


_EVENT_DELTAS: dict[str, tuple[int, int, int, int, int, int]] = {
    "pass_first_shot": (1, 0, 1, 0, 0, -1),
    "surgical_fix_success": (1, 0, 1, 1, 0, -1),
    "creative_breakthrough": (1, 1, 1, 1, 1, 0),
    "ambitious_prompt": (0, 1, 1, 0, 1, 1),
    "user_praise": (1, 0, 1, 1, 1, -1),
    "syntax_error": (-1, 1, 0, -1, 0, 1),
    "runtime_crash": (-1, 1, -1, -1, 0, 1),
    "visual_regression": (-1, 0, 0, 0, 1, 1),
    "stagnation": (-1, 1, 1, -1, 1, 1),
}


def step_state(vector: Iterable[int], event: str) -> TernaryEmotion:
    """Shift a ternary emotion vector cleanly in response to a coding or verification event."""
    v = normalize_vector(vector)
    delta = _EVENT_DELTAS.get(str(event or "").strip().lower())
    if not delta:
        return resolve_emotion(v)
    shifted = [v[i] + delta[i] for i in range(6)]
    return resolve_emotion(shifted)


def format_affect_directive(affect: TernaryEmotion | tuple[int, ...] | str) -> str:
    """Format a compact deterministic ternary affect directive that shapes style/craft without relaxing correctness."""
    if isinstance(affect, str):
        em = emotion_by_name(affect) or resolve_emotion((0, 0, 0, 0, 0, 0))
    elif isinstance(affect, TernaryEmotion):
        em = affect
    else:
        em = resolve_emotion(affect)
    origin = "synthesized" if em.is_novel else "human"
    val, aro, ag, warm, cur, ten = em.vector
    craft_cues: list[str] = []
    if cur > 0:
        craft_cues.append("rich palette/material contrast, custom SVGs, and multi-part detail")
    if warm > 0 or val > 0:
        craft_cues.append("inviting lighting, typography, and clear user feedback")
    if ag > 0 or ten > 0:
        craft_cues.append("strict collision/joint grounding, realistic seeded data, and edge-case checks")
    cue_text = "; ".join(craft_cues) if craft_cues else em.coding_style
    return (
        f"\nActive ternary affect [{origin}: {em.name}] vector={list(em.vector)}: "
        f"adopt {em.coding_style} ({cue_text}); reasoning focus: {em.reasoning_focus} (never skip correctness checks)."
    )


def select_affect_for_task(
    category: str,
    ask: str = "",
    *,
    pass_idx: int = 1,
    prev_reasons: list[str] | None = None,
) -> TernaryEmotion:
    """Deterministically select or step a 6-axis ternary affect state for coding or polish passes."""
    cat = str(category or "").lower()
    ask_l = str(ask or "").lower()
    if cat in ("threejs", "threejs-asset"):
        base = blend_emotions("wonder", "reverence")
    elif cat == "game" or any(w in ask_l for w in ("physics", "bounc", "collid", "game", "arcade")):
        base = blend_emotions("playfulness", "determination")
    elif cat in ("python", "rust"):
        base = blend_emotions("focus", "skepticism")
    else:
        base = blend_emotions("pride", "curiosity")
    if pass_idx <= 1:
        return base
    reasons = [str(r or "").lower() for r in (prev_reasons or ())]
    if any(r.startswith(("runtime_errors", "rust_compile_error", "missing_game_board", "missing_large_canvas")) for r in reasons):
        return step_state(base.vector, "syntax_error")
    if any("repair_no_visual_change" in r for r in reasons):
        return step_state(base.vector, "stagnation")
    return step_state(base.vector, "visual_regression")
