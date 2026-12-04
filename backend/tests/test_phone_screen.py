"""The phone app in a real browser: live plan, commands, the codes to scan and tokens climbing, for a real signed-in user."""
import json

from test_people_e2e import user_client

def test_phone_screen(stack, monkeypatch):
    from playwright.sync_api import sync_playwright
    _, base, _ = stack
    monkeypatch.setenv("CW_PUBLIC_BASE", base)
    alice, alice_id = user_client(stack[0], base, "phoneA")
    cookies = [{"name": c.name, "value": c.value, "url": base} for c in alice.cookies.jar]
    from app.main import agent
    chat = agent.chats.book(alice_id).index["active"]
    agent.tasks.start_plan(alice_id, chat, "a job", ["first step", "second step"])
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_cookies(cookies)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{base}/mobile")
        page.wait_for_selector("#live-plan:not([hidden])", state="attached", timeout=15000)
        page.wait_for_function("document.querySelectorAll('#commands-list code').length > 20")
        page.wait_for_function("document.querySelectorAll('#phone-links svg').length === 2")
        assert "first step" in page.inner_text("#live-plan")
        codes = page.locator("#commands-list code").all_text_contents()
        assert any(c.startswith("/goal") for c in codes) and any(c.startswith("/clear") for c in codes)
        assert not any(c.startswith("/image") or c.startswith("/god") for c in codes), "host commands stay hidden"

        # adding and deleting from the phone reaches the server
        page.evaluate("window.canvasSend({type:'plan_edit',op:'add',text:'added on the phone'})")
        page.wait_for_function("document.getElementById('live-plan').innerText.includes('added on the phone')")
        assert len(agent.tasks.plan(alice_id, chat)["steps"]) == 3
        page.evaluate("window.canvasSend({type:'plan_edit',op:'delete'})")
        page.wait_for_function("document.getElementById('live-plan').hidden")
        assert agent.tasks.plan(alice_id, chat) is None

        # making a command in the phone's form
        page.evaluate("""async () => { document.querySelector('[data-go="home"], [data-screen="home"]'); }""")
        page.evaluate("""() => { document.getElementById('command-name').value='recap'; document.getElementById('command-prompt').value='Summarize $ARGS';
                                 document.getElementById('command-form').requestSubmit(); }""")
        page.wait_for_function("[...document.querySelectorAll('#commands-list code')].some(c => c.textContent.startsWith('/recap'))")
        assert "recap" in agent.tasks.commands_of(alice_id)

        # a tokens message climbs on the phone, and only reaches that person
        page.evaluate("document.dispatchEvent(new CustomEvent('canvas-message',{detail:{type:'tokens_live',turn:1234,per_second:9.5}}))")
        assert "1,234" in page.inner_text("#live-tokens")
        assert errors == [], errors
        browser.close()
    agent.tasks.remove_command(alice_id, "recap")
    json.dumps(codes)
