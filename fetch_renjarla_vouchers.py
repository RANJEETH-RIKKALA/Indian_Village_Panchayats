import asyncio
import re
from pathlib import Path
import pandas as pd
from playwright.async_api import async_playwright

# --- CONFIGURATION (RENJARLA, 2025-2026) ---
FIN_YEAR = "2025-2026"
STATE_NAME = "Telangana"
STATE_CODE = "36"
DISTRICT_NAME = "Nizamabad"
BLOCK_NAME = "Mupkal"
VILLAGE_NAME = "Renjarla"
LOCAL_BODY_CODE = "209222"

PROXY_SERVER = "socks5://127.0.0.1:1080"
REPORT_URL = "https://egramswaraj.gov.in/dashBoardNew.do?entityType=V"

# Save directly to your synced Google Drive "Village Panchayat" folder
GDRIVE_DIRS = list(Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive/Village Panchayat"))
OUTPUT_DIR = GDRIVE_DIRS[0] if GDRIVE_DIRS else (Path.cwd() / "Village_Panchayat_Output")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_CSV = OUTPUT_DIR / f"eGramSwaraj_{VILLAGE_NAME}_Vouchers_{FIN_YEAR}.csv"


async def parse_voucher_detail_page(detail_page) -> dict:
    """Extract clean structured fields from getPaymentVoucherDetails.do."""
    await detail_page.wait_for_selector("text=Type Of Transaction", timeout=20000)
    await detail_page.wait_for_timeout(300)

    return await detail_page.evaluate(
        """() => {
            const norm = s => (s || "").replace(/\\s+/g, " ").trim();
            const labels = [
                "Type Of Transaction",
                "Activity Code",
                "Scheme Name",
                "Voucher Date",
                "Voucher No",
                "Account Head",
                "Expenditure Heads",
                "Amount (in Rs.)",
                "Particulars",
                "Attached File"
            ];

            const fields = {};
            const cells = Array.from(document.querySelectorAll("th, td"));

            for (let i = 0; i < cells.length; i++) {
                const txt = norm(cells[i].innerText);
                for (const lbl of labels) {
                    if (fields[lbl] !== undefined) continue;
                    if (txt.toLowerCase() === lbl.toLowerCase()) {
                        const nextVal = cells[i + 1] ? norm(cells[i + 1].innerText) : "";
                        if (!labels.some(l => l.toLowerCase() === nextVal.toLowerCase())) {
                            fields[lbl] = nextVal;
                        } else {
                            fields[lbl] = "";
                        }
                    } else if (txt.toLowerCase().startsWith(lbl.toLowerCase() + " ")) {
                        fields[lbl] = norm(txt.slice(lbl.length));
                    }
                }
            }

            let payment_mode = "";
            let payment_details = "";
            let to_whom_paid = "";
            let payment_amount_rs = "";

            for (const tr of document.querySelectorAll("table tr")) {
                const tds = Array.from(tr.querySelectorAll("td")).map(td => norm(td.innerText));
                if (
                    tds.length >= 4 &&
                    (tds[0].includes("PFMS") || tds[0].includes("NEFT") || tds[0].includes("RTGS") || /Account Type/i.test(tds[1]))
                ) {
                    payment_mode = tds[0];
                    payment_details = tds[1];
                    to_whom_paid = tds[2];
                    payment_amount_rs = tds[3];
                    break;
                }
            }

            return {
                type_of_transaction: fields["Type Of Transaction"] || "",
                activity_code: fields["Activity Code"] || "",
                scheme_name: fields["Scheme Name"] || "",
                account_head: fields["Account Head"] || "",
                expenditure_heads: fields["Expenditure Heads"] || "",
                detail_amount_rs: fields["Amount (in Rs.)"] || "",
                particulars: fields["Particulars"] || "",
                attached_file: fields["Attached File"] || "",
                payment_mode,
                payment_details,
                to_whom_paid,
                payment_amount_rs
            };
        }"""
    )


async def get_exp_vid_for_row(context, page, row_loc) -> str:
    """Read expVid from row HTML, or capture it from the popup URL if Angular builds it on click."""
    html = await row_loc.inner_html()
    m = re.search(r"expVid\s*[=:]\s*['\"]?(\d+)", html, re.IGNORECASE)
    if m:
        return m.group(1)

    pages_before = set(context.pages)
    link = row_loc.locator("td:nth-child(2) a, td:nth-child(2)").first
    await link.click(force=True)
    await page.wait_for_timeout(900)

    new_pages = [p for p in context.pages if p not in pages_before]
    if new_pages:
        pop = new_pages[-1]
        m_url = re.search(r"expVid=(\d+)", pop.url, re.IGNORECASE)
        exp_vid = m_url.group(1) if m_url else ""
        await pop.close()
        return exp_vid
    return ""


async def main():
    print(f"Target CSV: {OUTPUT_CSV}")

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            proxy={"server": PROXY_SERVER},
        )
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()

        await page.goto(REPORT_URL, wait_until="domcontentloaded", timeout=60000)

        print(
            "\n>>> In the browser window that just opened:\n"
            "    1. Select 2025-2026 -> Telangana -> Nizamabad -> Mupkal -> Renjarla\n"
            "    2. Enter the CAPTCHA and click 'Get Report'\n"
            "    3. Once the voucher table is visible on screen, press ENTER here..."
        )
        await asyncio.to_thread(input)

        rows = page.locator("table tbody tr")
        total_trs = await rows.count()
        records = []
        detail_tab = await context.new_page()

        for i in range(total_trs):
            row_loc = rows.nth(i)
            tds = [c.replace("\n", " ").strip() for c in await row_loc.locator("td").all_inner_texts()]
            if len(tds) < 6 or not re.match(r"^\d+\.?$", tds[0]):
                continue

            s_no = tds[0].rstrip(".")
            voucher_no, voucher_date, amount, vendor, status = tds[1:6]
            exp_vid = await get_exp_vid_for_row(context, page, row_loc)

            base_row = {
                "fin_year": FIN_YEAR,
                "state": STATE_NAME,
                "district": DISTRICT_NAME,
                "block": BLOCK_NAME,
                "village": VILLAGE_NAME,
                "s_no": s_no,
                "voucher_no": voucher_no,
                "voucher_date": voucher_date,
                "amount_rs": amount,
                "vendor": vendor,
                "status": status,
                "exp_vid": exp_vid,
            }

            if exp_vid:
                voucher_url = (
                    f"https://egramswaraj.gov.in/getPaymentVoucherDetails.do"
                    f"?localBodyCode={LOCAL_BODY_CODE}&stateCode={STATE_CODE}"
                    f"&finYear={FIN_YEAR}&expVid={exp_vid}"
                )
                await detail_tab.goto(voucher_url, wait_until="domcontentloaded", timeout=30000)
                details = await parse_voucher_detail_page(detail_tab)
                row_data = {**base_row, **details, "voucher_url": voucher_url}
                print(
                    f"[{s_no}] {voucher_no} | {details['particulars']} | "
                    f"File: {details['attached_file']}"
                )
            else:
                row_data = {**base_row, "voucher_url": ""}
                print(f"[{s_no}] {voucher_no} | expVid not found")

            records.append(row_data)
            pd.DataFrame(records).to_csv(OUTPUT_CSV, index=False)
            await page.wait_for_timeout(300)

        await detail_tab.close()
        await browser.close()
        print(f"\nDone! Saved {len(records)} clean voucher records to:\n{OUTPUT_CSV}")


if __name__ == "__main__":
    asyncio.run(main())