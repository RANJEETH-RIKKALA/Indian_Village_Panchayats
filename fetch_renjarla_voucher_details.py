import asyncio
import json
import re
from pathlib import Path
import pandas as pd
from playwright.async_api import async_playwright

STATE_NAME = "Telangana"
STATE_CODE = "36"
DISTRICT_NAME = "Nizamabad"
BLOCK_NAME = "Mupkal"
VILLAGE_NAME = "Renjarla"
LOCAL_BODY_CODE = "209222"
FIN_YEAR = "2025-2026"

GDRIVE_CANDIDATES = list(
    Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive/Village Panchayat")
)
OUTPUT_DIR = (
    GDRIVE_CANDIDATES[0]
    if GDRIVE_CANDIDATES
    else (Path.cwd() / "Village_Panchayat_Output")
)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


async def extract_voucher_details_from_page(detail_page) -> dict:
    await detail_page.wait_for_selector("text=Type Of Transaction", timeout=15000)
    await detail_page.wait_for_timeout(400)

    data = await detail_page.evaluate(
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
            const allCells = Array.from(document.querySelectorAll("th, td, label, strong, b, span"));

            for (let i = 0; i < allCells.length; i++) {
                const cellText = norm(allCells[i].innerText);
                for (const lbl of labels) {
                    if (!fields[lbl] && cellText.toLowerCase().startsWith(lbl.toLowerCase())) {
                        // Check if label & value are inside the same cell (e.g., "Expenditure Heads 2215:...")
                        const remainder = norm(cellText.slice(lbl.length));
                        if (remainder) {
                            fields[lbl] = remainder;
                            break;
                        }
                        for (let j = i + 1; j < Math.min(i + 5, allCells.length); j++) {
                            const cand = norm(allCells[j].innerText);
                            if (cand && !labels.some(l => l.toLowerCase() === cand.toLowerCase())) {
                                fields[lbl] = cand;
                                break;
                            }
                        }
                    }
                }
            }

            const payments = [];
            document.querySelectorAll("table tr").forEach(tr => {
                const tds = Array.from(tr.querySelectorAll("td")).map(td => norm(td.innerText));
                if (
                    tds.length >= 4 &&
                    (
                        tds[0].includes("PFMS") ||
                        tds[0].includes("NEFT") ||
                        tds[0].includes("RTGS") ||
                        tds[0].includes("Cash") ||
                        tds[0].includes("Cheque") ||
                        /Account Type/i.test(tds[1])
                    )
                ) {
                    payments.push({
                        mode_of_payment: tds[0],
                        details: tds[1],
                        to_whom_paid: tds[2],
                        amount_rs: tds[3],
                    });
                }
            });

            const lines = (document.body.innerText || "")
                .split("\\n")
                .map(norm)
                .filter(Boolean);

            return { fields, payments, full_text: lines.join(" | ") };
        }"""
    )

    f = data.get("fields", {})
    return {
        "voucher_url": detail_page.url,
        "type_of_transaction": f.get("Type Of Transaction", ""),
        "activity_code": f.get("Activity Code", ""),
        "scheme_name": f.get("Scheme Name", ""),
        "detail_voucher_date": f.get("Voucher Date", ""),
        "detail_voucher_no": f.get("Voucher No", ""),
        "account_head": f.get("Account Head", ""),
        "expenditure_heads": f.get("Expenditure Heads", ""),
        "detail_amount_rs": f.get("Amount (in Rs.)", ""),
        "particulars": f.get("Particulars", ""),
        "attached_file": f.get("Attached File", ""),
        "payments_json": json.dumps(data.get("payments", []), ensure_ascii=False),
        "voucher_full_text": data.get("full_text", ""),
    }


async def run():
    output_csv = (
        OUTPUT_DIR
        / f"eGramSwaraj_{VILLAGE_NAME}_Voucher_Details_{FIN_YEAR}_full.csv"
    )
    print(f"Output CSV path: {output_csv}")

    async with async_playwright() as p:
        # Attach to your already-open Chrome session (no new browser, no CAPTCHA!)
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]

        # Find the open dashBoardNew.do tab with Renjarla's report table
        report_page = None
        for pg in context.pages:
            if "dashBoardNew.do" in pg.url:
                report_page = pg
                break

        if not report_page:
            raise RuntimeError("Could not find open dashBoardNew.do tab in Chrome.")

        # Extract all 21 summary rows + expVid values directly from the live DOM
        summary_rows = await report_page.evaluate(
            """() => {
                const norm = s => (s || "").replace(/\\s+/g, " ").trim();
                const out = [];
                document.querySelectorAll("table tbody tr").forEach(tr => {
                    const tds = Array.from(tr.querySelectorAll("td")).map(td => norm(td.innerText));
                    if (tds.length < 6) return;
                    const s_no = tds[0].replace(/\\.$/, "");
                    if (!/^\\d+$/.test(s_no)) return;

                    const html = tr.innerHTML;
                    const m = html.match(/expVid\\s*[=:]\\s*['"]?(\\d+)/i) || html.match(/getPaymentVoucherDetails\\(['"]?(\\d+)/i);
                    out.push({
                        s_no,
                        voucher_no: tds[1],
                        voucher_date: tds[2],
                        amount: tds[3],
                        vendor: tds[4],
                        status: tds[5],
                        exp_vid: m ? m[1] : "",
                        row_html_snippet: html.slice(0, 300)
                    });
                });
                return out;
            }"""
        )

        print(f"Extracted {len(summary_rows)} voucher rows from open Renjarla report.")
        all_records = []
        detail_tab = await context.new_page()

        for idx, row in enumerate(summary_rows, start=1):
            exp_vid = row.pop("exp_vid", "")
            snippet = row.pop("row_html_snippet", "")

            if not exp_vid:
                # Click row's Voucher No link in report_page if expVid wasn't inline in HTML
                pages_before = set(context.pages)
                link = report_page.locator("table tbody tr").nth(idx - 1).locator("td:nth-child(2) a, td:nth-child(2)").first
                await link.click(force=True)
                await report_page.wait_for_timeout(1200)
                new_tabs = [pg for pg in context.pages if pg not in pages_before]
                if new_tabs:
                    pop = new_tabs[-1]
                    m = re.search(r"expVid=(\d+)", pop.url)
                    if m:
                        exp_vid = m.group(1)
                    await pop.close()

            base = {
                "fin_year": FIN_YEAR,
                "state": STATE_NAME,
                "district": DISTRICT_NAME,
                "block": BLOCK_NAME,
                "village": VILLAGE_NAME,
                **row,
            }

            if exp_vid:
                voucher_url = (
                    f"https://egramswaraj.gov.in/getPaymentVoucherDetails.do"
                    f"?localBodyCode={LOCAL_BODY_CODE}&stateCode={STATE_CODE}"
                    f"&finYear={FIN_YEAR}&expVid={exp_vid}"
                )
                await detail_tab.goto(voucher_url, wait_until="domcontentloaded", timeout=30000)
                details = await extract_voucher_details_from_page(detail_tab)
                rec = {**base, **details}
                print(
                    f"  [{idx}/{len(summary_rows)}] {row['voucher_no']} (expVid={exp_vid}) | "
                    f"Particulars: {details.get('particulars', '')}"
                )
            else:
                rec = {**base, "voucher_error": f"expVid not found ({snippet[:80]})"}
                print(f"  [{idx}/{len(summary_rows)}] {row['voucher_no']} -> expVid not found")

            all_records.append(rec)
            pd.DataFrame(all_records).to_csv(output_csv, index=False)

        await detail_tab.close()
        print(f"\nDone! Saved {len(all_records)} Renjarla vouchers -> {output_csv}")


if __name__ == "__main__":
    asyncio.run(run())