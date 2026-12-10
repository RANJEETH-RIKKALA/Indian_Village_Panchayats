import asyncio
import json
from pathlib import Path
import pandas as pd
from playwright.async_api import async_playwright

# --- CONFIGURATION ---
STATE_NAME = "Telangana"
DISTRICT_NAME = "Nizamabad"
BLOCK_NAME = "Mupkal"
FIN_YEAR = "2025-2026"
PROXY_SERVER = "socks5://127.0.0.1:1080"

VILLAGES = [
    "Kothapalli",
    "Mupkal",
    "Nagampet",
    "Nalloor",
    "Renjarla",
    "Vempally",
    "Venchiryal",
]

GDRIVE_CANDIDATES = list(Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive/Village Panchayat"))
OUTPUT_DIR = GDRIVE_CANDIDATES[0] if GDRIVE_CANDIDATES else (Path.cwd() / "Village_Panchayat_Output")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


async def select_by_label_ci(locator, target: str, timeout_ms: int = 12000):
    deadline = asyncio.get_event_loop().time() + (timeout_ms / 1000.0)
    while asyncio.get_event_loop().time() < deadline:
        options = await locator.locator("option").all_inner_texts()
        for opt in options:
            clean = opt.strip()
            if clean and clean.lower() != "select" and target.lower() in clean.lower():
                await locator.select_option(label=clean)
                return True
        await asyncio.sleep(0.35)
    return False


async def fill_cascading_dropdowns(page, village: str):
    selects = page.locator("select")
    count = await selects.count()
    if count < 5:
        print(f"  [!] Expected 5 dropdowns on form, found {count}")
        return False

    for idx, val in enumerate([FIN_YEAR, STATE_NAME, DISTRICT_NAME, BLOCK_NAME, village]):
        if not await select_by_label_ci(selects.nth(idx), val):
            print(f"  [!] Could not select '{val}' in dropdown #{idx + 1}")
            return False
        await page.wait_for_timeout(700)
    return True


async def extract_page_or_modal_details(target_page) -> dict:
    """Extract structured key-value pairs and full text from a voucher detail page or modal."""
    info = {}
    try:
        # Grab any 2-column label/value table rows or definition pairs
        pairs = await target_page.evaluate(
            """() => {
                const out = {};
                document.querySelectorAll('table tr').forEach(tr => {
                    const cells = Array.from(tr.querySelectorAll('th, td')).map(c => c.innerText.trim());
                    if (cells.length === 2 && cells[0] && cells[1] && cells[0].length < 80) {
                        out[cells[0]] = cells[1];
                    } else if (cells.length > 2) {
                        for (let i = 0; i < cells.length - 1; i += 2) {
                            const k = cells[i];
                            const v = cells[i + 1];
                            if (k && v && k.length < 80 && !out[k]) out[k] = v;
                        }
                    }
                });
                return out;
            }"""
        )
        if pairs:
            info["voucher_kv_json"] = json.dumps(pairs, ensure_ascii=False)

        raw_lines = [
            ln.strip()
            for ln in (await target_page.locator("body").inner_text()).splitlines()
            if ln.strip()
        ]
        info["voucher_full_text"] = " | ".join(raw_lines)
    except Exception as e:
        info["voucher_extract_error"] = str(e)
    return info


async def open_and_scrape_voucher(context, page, voucher_link_locator, base_record: dict) -> dict:
    """Click a Voucher No link/button, handle popup window or same-page navigation, and return enriched dict."""
    popup_task = asyncio.create_task(context.wait_for_event("page", timeout=4000))
    url_before = page.url

    await voucher_link_locator.scroll_into_view_if_needed()
    await voucher_link_locator.click(force=True)

    # Case 1: Voucher opened in a new popup tab/window
    try:
        popup = await popup_task
        await popup.wait_for_load_state("domcontentloaded", timeout=15000)
        await popup.wait_for_timeout(1200)
        details = await extract_page_or_modal_details(popup)
        details["voucher_url"] = popup.url
        await popup.close()
        return {**base_record, **details}
    except Exception:
        if not popup_task.done():
            popup_task.cancel()

    # Case 2: Voucher navigated in the same page or opened a modal/section
    await page.wait_for_timeout(1500)
    details = await extract_page_or_modal_details(page)
    details["voucher_url"] = page.url

    if page.url != url_before:
        back_btn = page.locator("button:has-text('Back'), a:has-text('Back'), input[value*='Back' i]").first
        if await back_btn.is_visible():
            await back_btn.click(force=True)
            await page.wait_for_timeout(1200)
        else:
            await page.go_back(wait_until="domcontentloaded")
            await page.wait_for_timeout(1200)
    else:
        # Close modal if a dialog opened in-place
        close_btn = page.locator("button:has-text('Close'), button.close, [aria-label='Close']").first
        if await close_btn.is_visible():
            await close_btn.click(force=True)
            await page.wait_for_timeout(600)

    return {**base_record, **details}


def parse_row_cells(cells: list[str], village: str) -> dict | None:
    """Map row cells reliably even when S.No. is blank or shifted."""
    cleaned = [c.strip() for c in cells]
    # Filter out rows that don't have at least 5 non-empty fields
    non_empty = [c for c in cleaned if c]
    if len(non_empty) < 5:
        return None

    # Standard eGramSwaraj columns: S.No. | Voucher No | Voucher Date | Amount | Vendor | Status
    if len(cleaned) >= 6:
        s_no, voucher_no, voucher_date, amount, vendor, status = cleaned[:6]
    else:
        s_no = ""
        voucher_no, voucher_date, amount, vendor = cleaned[:4]
        status = cleaned[4] if len(cleaned) > 4 else ""

    return {
        "fin_year": FIN_YEAR,
        "state": STATE_NAME,
        "district": DISTRICT_NAME,
        "block": BLOCK_NAME,
        "village": village,
        "s_no": s_no,
        "voucher_no": voucher_no,
        "voucher_date": voucher_date,
        "amount": amount,
        "vendor": vendor,
        "status": status,
    }


async def run():
    output_csv = OUTPUT_DIR / f"eGramSwaraj_{BLOCK_NAME}_Expenditure_{FIN_YEAR}_Detailed.csv"
    print(f"Saving detailed output to: {output_csv}")
    url = "https://egramswaraj.gov.in/dashBoardNew.do?entityType=V"

    all_rows = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            proxy={"server": PROXY_SERVER},
        )
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()

        for v_idx, village in enumerate(VILLAGES, start=1):
            print(f"\n[{v_idx}/{len(VILLAGES)}] Village: {village}")
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(1200)

            if not await fill_cascading_dropdowns(page, village):
                print(f"  [!] Skipping {village} due to dropdown issue.")
                continue

            captcha_input = page.locator("input[placeholder*='Captcha' i], input[name*='captcha' i], input[id*='captcha' i]").first
            if await captcha_input.is_visible():
                await captcha_input.click()

            print(
                f"  >>> Dropdowns filled for {village}. Solve CAPTCHA & click 'Get Report' in Chrome,\n"
                "  >>> then press ENTER here (or type 'skip' + ENTER)..."
            )
            cmd = (await asyncio.to_thread(input)).strip().lower()
            if cmd == "skip":
                continue

            await page.wait_for_timeout(1500)

            rows = page.locator("table tbody tr")
            row_count = await rows.count()
            print(f"  Found {row_count} voucher row(s) for {village}. Opening each voucher for details...")

            for r_idx in range(row_count):
                row_loc = rows.nth(r_idx)
                cells = await row_loc.locator("td").all_inner_texts()
                base_rec = parse_row_cells(cells, village)
                if not base_rec:
                    continue

                voucher_link = row_loc.locator("td a, td button").first
                if await voucher_link.count() > 0:
                    enriched = await open_and_scrape_voucher(context, page, voucher_link, base_rec)
                    all_rows.append(enriched)
                    print(f"    [{r_idx + 1}/{row_count}] {base_rec['voucher_no']} ({base_rec['amount']}) -> details captured")
                else:
                    all_rows.append(base_rec)
                    print(f"    [{r_idx + 1}/{row_count}] {base_rec['voucher_no']} -> no clickable link")

                # Save incremental checkpoint every 5 vouchers
                if len(all_rows) % 5 == 0 and all_rows:
                    pd.DataFrame(all_rows).to_csv(output_csv, index=False)

            if all_rows:
                pd.DataFrame(all_rows).to_csv(output_csv, index=False)
                print(f"  Saved {len(all_rows)} cumulative rows -> {output_csv}")

        print(f"\nDone! Total detailed voucher rows saved: {len(all_rows)}")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(run())