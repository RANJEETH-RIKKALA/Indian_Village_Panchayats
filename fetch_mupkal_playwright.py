import asyncio
from pathlib import Path
import pandas as pd
from playwright.async_api import async_playwright

# --- CONFIGURATION ---
STATE_NAME = "Telangana"
DISTRICT_NAME = "Nizamabad"
BLOCK_NAME = "Mupkal"
FIN_YEAR = "2025-2026"
PROXY_SERVER = "socks5://127.0.0.1:1080"

MUPKAL_GPS = [
    "Kothapalli - కొత్తపల్లి (209216)",
    "Mupkal - ముప్కాల్ (209218)",
    "Nagampet - నాగంపేట్ (209219)",
    "Nalloor - నల్లూర్ (209221)",
    "Renjarla - రేంజర్ల (209222)",
    "Vempally - వేంపల్లి (209228)",
    "Venchiryal - వెంచిర్యాల్ (209229)",
]

GDRIVE_CANDIDATES = list(Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive/Village Panchayat"))
OUTPUT_DIR = GDRIVE_CANDIDATES[0] if GDRIVE_CANDIDATES else (Path.cwd() / "Village_Panchayat_Output")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


async def wait_and_select(page, target_text: str, timeout_ms: int = 12000):
    deadline = asyncio.get_event_loop().time() + (timeout_ms / 1000.0)
    while asyncio.get_event_loop().time() < deadline:
        selects = page.locator("select")
        for i in range(await selects.count()):
            sel = selects.nth(i)
            opts = [o.strip() for o in await sel.locator("option").all_inner_texts()]
            match = next((o for o in opts if target_text.lower() in o.lower()), None)
            if match:
                await sel.select_option(label=match)
                return True
        await page.wait_for_timeout(400)
    return False


async def scrape_gp_bank_accounts(page, gp_label: str, all_rows: list):
    """Find the 'Bank Accounts of Panchayat' table, click the eye icon on each row, and scrape Passbook Details."""
    # Locate the Bank Accounts table by its header column 'View Passbook'
    bank_table = page.locator("table:has(th:has-text('View Passbook'))").first
    try:
        await bank_table.wait_for(state="visible", timeout=10000)
    except Exception:
        print(f"  [!] 'Bank Accounts of Panchayat' table not visible for {gp_label}")
        return

    account_rows = bank_table.locator("tbody tr")
    acc_count = await account_rows.count()
    print(f"  Found {acc_count} bank account(s) for {gp_label}")

    for idx in range(acc_count):
        acc_row = account_rows.nth(idx)
        cells = [c.strip() for c in await acc_row.locator("td").all_inner_texts()]
        # Columns: # S.No. | Bank Name | Account No. | Branch Name | IFSC Code | Balance | View Passbook
        bank_name = cells[1] if len(cells) > 1 else ""
        account_no = cells[2] if len(cells) > 2 else ""
        branch_name = cells[3] if len(cells) > 3 else ""
        ifsc_code = cells[4] if len(cells) > 4 else ""
        closing_balance = cells[5] if len(cells) > 5 else ""

        # Click the eye-icon button/element in the last column ('View Passbook')
        eye_target = acc_row.locator("td:last-child button, td:last-child a, td:last-child img, td:last-child i, td:last-child svg").first
        await eye_target.scroll_into_view_if_needed()
        await eye_target.click(force=True)

        # Wait for the 'Passbook Details' modal and its transaction table to render
        passbook_modal = page.locator("div:has(> h2:has-text('Passbook Details')), .modal-content:has-text('Passbook Details'), [role='dialog']:has-text('Passbook Details')").last
        try:
            await passbook_modal.wait_for(state="visible", timeout=8000)
            await passbook_modal.locator("table tbody tr").first.wait_for(state="visible", timeout=8000)
        except Exception:
            await page.wait_for_timeout(2000)

        # Scroll inside the modal container in case additional rows lazy-load
        await passbook_modal.evaluate(
            """(el) => {
                el.scrollTop = el.scrollHeight;
                el.querySelectorAll('*').forEach(c => {
                    if (c.scrollHeight > c.clientHeight) c.scrollTop = c.scrollHeight;
                });
            }"""
        )
        await page.wait_for_timeout(800)

        tx_rows = passbook_modal.locator("table tbody tr")
        tx_count = await tx_rows.count()

        for r_idx in range(tx_count):
            tx_cells = [c.strip() for c in await tx_rows.nth(r_idx).locator("td").all_inner_texts()]
            if len(tx_cells) >= 4:
                all_rows.append({
                    "fin_year": FIN_YEAR,
                    "state": STATE_NAME,
                    "district": DISTRICT_NAME,
                    "block": BLOCK_NAME,
                    "gp_name": gp_label,
                    "account_sno": idx + 1,
                    "bank_name": bank_name,
                    "account_no": account_no,
                    "branch_name": branch_name,
                    "ifsc_code": ifsc_code,
                    "closing_balance": closing_balance,
                    "date": tx_cells[0],
                    "description": tx_cells[1],
                    "transaction_amount": tx_cells[2],
                    "available_balance": tx_cells[3],
                })

        print(f"    [{idx + 1}/{acc_count}] {bank_name} ({account_no}): {tx_count} transactions")

        # Click the blue circular 'X' close button in Passbook Details modal
        close_btn = passbook_modal.locator("button, a, span, i").first
        if await close_btn.is_visible():
            await close_btn.click(force=True)
        else:
            await page.keyboard.press("Escape")
        await page.wait_for_timeout(800)


async def run():
    output_csv = OUTPUT_DIR / f"Mupkal_All_Villages_Transactions_{FIN_YEAR}.csv"
    print(f"Saving output to: {output_csv}")

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            proxy={"server": PROXY_SERVER},
        )
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()

        await page.goto("https://meripanchayat.gov.in/citizen/gp", wait_until="domcontentloaded", timeout=60000)

        print(
            "\n=== ACTION REQUIRED IN BROWSER ===\n"
            f"1. Select Financial Year ({FIN_YEAR}), {STATE_NAME}, {DISTRICT_NAME}, {BLOCK_NAME}, and {MUPKAL_GPS[0]}, then click 'Go to Panchayat Website'.\n"
            "2. Click 'Funds' -> 'Funds' in the left sidebar so the 'Bank Accounts of Panchayat' table is visible.\n"
            "3. Press ENTER here in the terminal..."
        )
        await asyncio.to_thread(input)

        all_rows = []

        for gp_idx, gp_label in enumerate(MUPKAL_GPS, start=1):
            print(f"\n[{gp_idx}/{len(MUPKAL_GPS)}] Processing GP: {gp_label}")

            if gp_idx > 1:
                await page.goto("https://meripanchayat.gov.in/citizen/setMeriPanchayat", wait_until="domcontentloaded")
                await page.wait_for_timeout(1500)

                ok = True
                for choice in [FIN_YEAR, STATE_NAME, DISTRICT_NAME, BLOCK_NAME, gp_label]:
                    if not await wait_and_select(page, choice):
                        print(f"  [!] Timed out waiting for option: {choice}")
                        ok = False
                        break
                    await page.wait_for_timeout(800)

                if not ok:
                    continue

                go_btn = page.locator(
                    "button:has-text('Go to Panchayat'), a:has-text('Go to Panchayat'), "
                    "button:has-text('Submit'), button:has-text('Proceed')"
                ).first
                await go_btn.scroll_into_view_if_needed()
                await go_btn.click(force=True)

                try:
                    await page.wait_for_url("**/citizen/gp**", timeout=15000)
                except Exception:
                    await page.wait_for_timeout(3000)

                # Click 'Funds' parent menu, then 'Funds' sub-item in left sidebar
                funds_parent = page.locator("a:has-text('Funds'), span:has-text('Funds')").first
                if await funds_parent.is_visible():
                    await funds_parent.click(force=True)
                    await page.wait_for_timeout(800)

                funds_sub = page.locator("a:has-text('Funds'), span:has-text('Funds')").nth(1)
                if await funds_sub.is_visible():
                    await funds_sub.click(force=True)
                    await page.wait_for_timeout(2000)

            await scrape_gp_bank_accounts(page, gp_label, all_rows)

            if all_rows:
                pd.DataFrame(all_rows).to_csv(output_csv, index=False)

        print(f"\nDone! Saved {len(all_rows)} rows for {BLOCK_NAME} to:\n{output_csv}")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(run())