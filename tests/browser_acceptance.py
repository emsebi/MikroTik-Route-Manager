"""Real Chromium clean-install acceptance using a disposable REST fixture."""
from pathlib import Path
import subprocess
import time
from playwright.sync_api import sync_playwright, expect

BASE='http://127.0.0.1:18088'
OUT=Path('browser-acceptance')
OUT.mkdir(exist_ok=True)
ADMIN='isolated-browser-test-123456'
API='fixture-password-1234'

with sync_playwright() as p:
    browser=p.chromium.launch(args=['--no-sandbox'])
    context=browser.new_context(permissions=['clipboard-read','clipboard-write'])
    page=context.new_page()
    errors=[]
    page.on('pageerror',lambda e: errors.append(str(e)))
    try:
        page.goto(BASE+'/login')
        expect(page.locator('form[action="/setup"]')).to_be_visible()
        page.screenshot(path=str(OUT/'first-setup.png'),full_page=True)
        page.locator('[name=password]').fill(ADMIN)
        page.locator('[name=confirm]').fill(ADMIN)
        page.locator('form[action="/setup"] button[type=submit]').click()
        page.wait_for_url('**/admin#settings')
        form=page.locator('#router-connection-form')
        expect(form).to_be_visible()
        assert form.locator('[name=port]').input_value()=='80'
        assert form.locator('[name=scheme]').input_value()=='http'
        expect(page.locator('#router-advanced-options')).not_to_have_attribute('open','')
        form.locator('[name=router_name]').fill('Acceptance router')
        form.locator('[name=host]').fill('route-fixture')
        form.locator('[name=port]').fill('8080')
        form.locator('[name=username]').fill('fixture-api')
        form.locator('[name=password]').fill(API)
        form.locator('[data-save-generate]').click()
        output=page.locator('#router-script-output')
        expect(output).to_be_visible()
        script=output.input_value()
        assert 'name="www"' in script and 'port=8080' in script and API in script
        assert 'www-ssl' not in script and '/certificate' not in script
        page.locator('[data-copy-router-script]').click()
        assert page.evaluate('navigator.clipboard.readText()')==script
        page.locator('form[action="/admin/router/test"] button').click()
        page.wait_for_url('**/admin?router=main#settings')
        row=page.locator('tr').filter(has_text='Acceptance router')
        expect(row).to_contain_text('FIXTURE-ROUTER')
        expect(row).to_contain_text('Connected')
        expect(row).to_contain_text('CHR-fixture')
        assert API not in page.content()
        # A regular browser must reach the root page without administrator cookies.
        guest=browser.new_context()
        visitor=guest.new_page()
        response=visitor.goto(BASE+'/',timeout=12000)
        assert response.status==200 and visitor.url==BASE+'/'
        expect(visitor.locator('a[href="/login"]')).to_be_visible()
        expect(visitor.locator('form[action="/login"]')).to_have_count(0)
        expect(visitor.locator('main')).to_contain_text('اتصال فعالی')
        visitor.goto(BASE+'/admin',timeout=12000)
        assert visitor.url==BASE+'/login'
        expect(visitor.locator('form[action="/login"]')).to_be_visible()
        guest.close()
        # Explicit regeneration reuses stored password; ordinary page never exposes it.
        page.locator('#router-connection-form [data-save-generate]').click()
        expect(page.locator('#router-script-output')).to_be_visible()
        assert API in page.locator('#router-script-output').input_value()
        page.locator('form[action="/admin/router/test"] button').click()
        for lang in ('fa','en'):
            page.locator('[data-set-lang="'+lang+'"]').first.click()
            page.locator('[data-admin-tab="settings"]').click()
            expect(page.locator('#router-connection-form')).to_be_visible()
            page.locator('[data-admin-tab="profiles"]').click()
            expect(page.locator('[data-admin-panel="profiles"]')).to_be_visible()
            page.locator('[data-admin-tab="destinations"]').click()
            expect(page.locator('[data-admin-panel="destinations"]')).to_be_visible()
        # Add-router draft must not trap the administrator or change the current router.
        def open_add_router():
            page.locator('[data-admin-tab="settings"]').click()
            page.locator('a[href*="new=1"]').click()
            expect(page.locator('[data-admin-panel="add-router"]')).to_be_visible()
            expect(page.locator('[data-admin-tab="add-router"]')).to_have_attribute('aria-selected','true')
            draft=page.locator('#router-connection-form')
            expect(draft.locator('[name=new_router]')).to_have_value('1')
            expect(draft.locator('[name=host]')).to_have_value('')
            draft.locator('[name=router_name]').fill('Unsaved draft')
            return draft
        existing_tabs=page.locator('[data-admin-tab]').evaluate_all('(nodes)=>nodes.map(n=>n.dataset.adminTab)')
        for tab in existing_tabs:
            open_add_router()
            expect(page.locator('[data-admin-tab="'+tab+'"]')).to_be_visible()
            page.locator('[data-admin-tab="'+tab+'"]').click()
            page.wait_for_url('**/admin?router=main#'+tab)
            expect(page.locator('[data-admin-panel="'+tab+'"]')).to_be_visible()
            expect(page.locator('[data-admin-panel="add-router"]')).to_have_count(0)
        open_add_router()
        page.screenshot(path=str(OUT/'add-router-navigation.png'),full_page=True)
        page.locator('[data-cancel-add-router]').first.click()
        page.wait_for_url('**/admin?router=main#settings')
        expect(page.locator('#router-connection-form [name=new_router]')).to_have_value('0')
        expect(page.locator('#router-connection-form [name=router_name]')).to_have_value('Acceptance router')
        expect(page.locator('#router-connection-form [name=host]')).to_have_value('route-fixture')
        expect(page.locator('tr').filter(has_text='Unsaved draft')).to_have_count(0)
        page.locator('[data-admin-tab="destinations"]').click()
        # Seed verified snapshots in disposable database: no external provider dependency.
        subprocess.run(['docker','exec','mikrotik-route-manager','python','-c',
            "import app,time,json; a=app.UNIFIED_APP; app.unified.ensure(a); c=app.admin_db(); cx=c.__enter__(); cx.executemany('INSERT OR REPLACE INTO unified_asn_cache(asn,prefixes,fetched,provider) VALUES(?,?,?,?)',[(15169,json.dumps(['8.8.8.0/24']),int(time.time()),'fixture'),(32934,json.dumps(['157.240.0.0/16']),int(time.time()),'fixture')]); c.__exit__(None,None,None)"],check=True)
        panel=page.locator('[data-admin-panel="destinations"]')
        panel.locator('details summary').first.click()
        form=panel.locator('[data-unified-form]').first
        form.locator('[name=label]').fill('Combined acceptance')
        form.locator('[name=address]').fill('DST-ACCEPTANCE')
        form.locator('[name=target_router]').select_option('main')
        form.locator('[data-unified-preset]').select_option('15169, 36040')
        # Enter ASN manually to use fixture cache.
        form.locator('[data-unified-sources] [name=asn_label]').first.fill('Google')
        form.locator('[data-unified-sources] [name=asn_value]').first.fill('15169')
        form.locator('[data-unified-add]').click()
        form.locator('[data-unified-sources] [name=asn_label]').nth(1).fill('Meta')
        form.locator('[data-unified-sources] [name=asn_value]').nth(1).fill('32934')
        form.locator('[name=publish]').check()
        form.locator('[name=filename]').fill('acceptance')
        form.locator('[name=auto]').uncheck()
        # Plain Save must publish the initial file even when daily updates are off.
        form.locator('button').filter(has_text='Save / ذخیره').click()
        page.wait_for_url('**/admin?router=main#destinations')
        card=page.locator('section.card').filter(has=page.locator('h3',has_text='Combined acceptance')).last
        for _ in range(25):
            if 'Success' in card.locator('[role=status]').inner_text(): break
            page.wait_for_timeout(1000)
            page.reload()
        expect(card.locator('[role=status]')).to_have_text('Success')
        result=context.request.get(BASE+'/exports/acceptance.rsc')
        assert result.status==200 and '8.8.8.0/24' in result.text() and '157.240.0.0/16' in result.text()
        assert 'EMS-FEED:acceptance | AS15169 Google' in result.text()
        assert 'EMS-FEED:acceptance | AS32934 Meta' in result.text()
        subprocess.run(['docker','exec','mikrotik-route-manager','python','-c',
            "import app; r=app.router_request('GET','ip/firewall/address-list'); assert {x['address']:x['comment'] for x in r if x['list']=='DST-ACCEPTANCE'}=={'8.8.8.0/24':'EMS-DST:v1 | AS15169 Google','157.240.0.0/16':'EMS-DST:v1 | AS32934 Meta'}"],check=True)
        page.screenshot(path=str(OUT/'destination-success.png'),full_page=True)
        page.locator('[data-admin-tab="settings"]').click()
        page.screenshot(path=str(OUT/'router-connected.png'),full_page=True)
        assert not errors,errors
        subprocess.run(['docker','restart','mikrotik-route-manager'],check=True)
        for _ in range(20):
            try:
                if context.request.get(BASE+'/healthz',timeout=2000).ok: break
            except Exception:
                time.sleep(1)
        page.goto(BASE+'/admin?router=main#settings')
        expect(page.locator('tr').filter(has_text='Acceptance router')).to_contain_text('FIXTURE-ROUTER')
        assert context.request.get(BASE+'/exports/acceptance.rsc').ok
        guest=browser.new_context()
        visitor=guest.new_page()
        response=visitor.goto(BASE+'/',timeout=12000)
        assert response.status==200 and visitor.url==BASE+'/'
        expect(visitor.locator('form[action="/login"]')).to_have_count(0)
        expect(visitor.locator('a[href="/login"]')).to_be_visible()
        guest.close()
        print('Fresh installer, first login, HTTP REST, combined save/script, clipboard, identity, ASN list, RSC and restart persistence passed.')
    except Exception:
        page.screenshot(path=str(OUT/'failure.png'),full_page=True)
        raise
    finally:
        browser.close()
