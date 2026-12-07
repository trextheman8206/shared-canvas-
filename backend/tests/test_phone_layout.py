"""Nothing in the phone's chat may stick out of its card, or make the page scroll sideways, on any phone size."""
import os

import pytest

from test_remote_users import user_client

SIZES = [(320, 640), (360, 740), (390, 844), (430, 932), (768, 1024)]
# Everything in the chat card that sticks out of it on any side, except what scrolls inside its own box.
MEASURE = """() => {
  const box = document.querySelector('.chat-card'), card = box.getBoundingClientRect();
  const out = [];
  box.querySelectorAll('*').forEach((el) => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || el.closest('.messages > *, #live-plan ol > *, .slash-menu > *')) return;
    if (r.left < card.left - 0.5 || r.right > card.right + 0.5 || r.top < card.top - 0.5 || r.bottom > card.bottom + 0.5) out.push([el.tagName, el.id || el.className, Math.round(r.left), Math.round(r.right), Math.round(r.top), Math.round(r.bottom)]);
  });
  const hidden = [];
  for (const id of ['prompt', 'send', 'voice', 'talk', 'option-plan', 'option-attach', 'option-claude', 'option-review']) {
    const el = document.getElementById(id);
    el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect(), nav = document.querySelector('nav').getBoundingClientRect();
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (r.bottom > nav.top || r.top < 0 || !(top === el || el.contains(top) || top?.contains(el))) hidden.push(id);
  }
  return { card: [Math.round(card.left), Math.round(card.right), Math.round(card.top), Math.round(card.bottom)], width: innerWidth, scroll: document.documentElement.scrollWidth, out, hidden,
           messages: Math.round(document.getElementById('messages').getBoundingClientRect().height) };
}"""


@pytest.mark.parametrize("width,height", SIZES)
def test_chat_stays_inside_its_card(stack, width, height):
    from playwright.sync_api import sync_playwright
    control, base, _ = stack
    alice, alice_id = user_client(control, base, f"layout{width}")
    cookies = [{"name": c.name, "value": c.value, "url": base} for c in alice.cookies.jar]
    from app.main import agent
    chat = agent.chats.book(alice_id).index["active"]
    agent.tasks.start_plan(alice_id, chat, "a job", ["a first step with quite a long description that has to wrap on a small phone", "second"])
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=2, has_touch=True, is_mobile=True)
        context.add_cookies(cookies)
        page = context.new_page()
        page.goto(f"{base}/mobile")
        page.wait_for_selector("#live-plan:not([hidden])", state="attached", timeout=15000)
        page.evaluate("""() => { document.querySelector('[data-go="chat"]').click(); }""")
        page.wait_for_selector(".chat-card", state="visible")
        page.wait_for_timeout(400)
        # At its fullest: a long chat, the review box and the command list all open.
        page.evaluate("""() => {
          document.getElementById('messages').append(...Array.from({ length: 30 }, (_, i) => Object.assign(document.createElement('div'), { textContent: 'message ' + i })));
          document.getElementById('review-card').hidden = false;
          document.querySelector('.chat-options').open = true;  // "Options for this reply" folds the option buttons away until opened
          const prompt = document.getElementById('prompt');
          prompt.value = '/'; prompt.dispatchEvent(new Event('input'));
        }""")
        page.wait_for_timeout(200)
        found = page.evaluate(MEASURE)
        if os.environ.get("CW_LAYOUT_SHOTS"):
            page.locator(".chat-card").screenshot(path=os.path.join(os.environ["CW_LAYOUT_SHOTS"], f"chat{width}.png"))
            page.screenshot(path=os.path.join(os.environ["CW_LAYOUT_SHOTS"], f"page{width}.png"))
        browser.close()
    agent.tasks.delete_plan(alice_id, chat)
    assert not found["out"], found
    assert found["scroll"] <= found["width"], found
    assert not found["hidden"], (found["hidden"], found)
    assert found["messages"] >= 150, found
