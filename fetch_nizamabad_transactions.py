import os
import time
from pathlib import Path
import pandas as pd
import requests

# --- CONFIGURATION ---
STATE_ID = 36           # Telangana
DISTRICT_ID = 471       # Nizamabad
FIN_YEAR = "2025-2026"  # Change to "2024-2025" for previous financial year
PROXY_URL = "socks5h://127.0.0.1:1080"  # Active SSH tunnel to india-proxy-vm

# Automatically save to Google Drive for Desktop "Village Panchayat" folder if present, else local folder
GDRIVE_CANDIDATES = list(Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive/Village Panchayat"))
if GDRIVE_CANDIDATES:
    OUTPUT_DIR = GDRIVE_CANDIDATES[0]
else:
    OUTPUT_DIR = Path.cwd() / "Village_Panchayat_Output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accesskey": "541C469D-4E5E-4A72-8F84-DB9AF490F362",
    "Appversion": "1.0.0",
    "Content-Type": "application/json",
    "Origin": "https://meripanchayat.gov.in",
    "Referer": "https://meripanchayat.gov.in/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
}

session = requests.Session()
session.headers.update(HEADERS)
session.proxies.update({"http": PROXY_URL, "https": PROXY_URL})


def extract_list(resp_json):
    """Safely extract the list of records regardless of wrapper key name."""
    if isinstance(resp_json, list):
        return resp_json
    if isinstance(resp_json, dict):
        for k in ["data", "result", "records", "list", "transactions", "bankDetails", "accountDetails"]:
            if isinstance(resp_json.get(k), list):
                return resp_json[k]
        for v in resp_json.values():
            if isinstance(v, list):
                return v
    return []


def fetch_nizamabad_transactions():
    print(f"Output directory: {OUTPUT_DIR}")
    blocks_url = (
        f"https://egramswaraj.gov.in/meri_panchayat/api/prd/master/v1/"
        f"getBlockPanchayatList/{STATE_ID}/{DISTRICT_ID}/P/2?fYear={FIN_YEAR}"
    )
    blocks = extract_list(session.get(blocks_url, timeout=30).json())
    print(f"Found {len(blocks)} blocks in Nizamabad ({DISTRICT_ID}) for FY {FIN_YEAR}.")

    all_rows = []
    output_csv = OUTPUT_DIR / f"Nizamabad_All_Villages_Transactions_{FIN_YEAR}.csv"

    for b_idx, b in enumerate(blocks, start=1):
        block_code = b.get("localBodyCode") or b.get("blockCode") or b.get("code") or b.get("id")
        block_name = b.get("localBodyNameEnglish") or b.get("localBodyName") or b.get("name") or str(block_code)

        gps_url = (
            f"https://egramswaraj.gov.in/meri_panchayat/api/prd/master/v1/"
            f"getBlockPanchayatList/{STATE_ID}/{block_code}/P/3?fYear={FIN_YEAR}"
        )
        gps = extract_list(session.get(gps_url, timeout=30).json())
        print(f"\n[{b_idx}/{len(blocks)}] Block: {block_name} ({block_code}) -> {len(gps)} villages")

        for gp in gps:
            gp_code = gp.get("localBodyCode") or gp.get("gpCode") or gp.get("code") or gp.get("id")
            gp_name = gp.get("localBodyNameEnglish") or gp.get("localBodyName") or gp.get("name") or str(gp_code)

            fund_url = (
                f"https://egramswaraj.gov.in/meri_panchayat/api/scheme/v1/getFund"
                f"?stateId={STATE_ID}&fYear={FIN_YEAR}&LocalBodyTypeCode=3&localBodyCode={gp_code}"
            )
            try:
                fund_json = session.get(fund_url, timeout=30).json()
            except Exception as e:
                print(f"  [!] getFund failed for {gp_name} ({gp_code}): {e}")
                continue

            # Extract bank accounts list from getFund response
            accounts = []
            if isinstance(fund_json, dict):
                for v in fund_json.values():
                    if isinstance(v, list) and v and isinstance(v[0], dict) and any("account" in k.lower() for k in v[0]):
                        accounts = v
                        break
                if not accounts:
                    accounts = extract_list(fund_json)

            for acc in accounts:
                acc_no = acc.get("accountNo") or acc.get("accountNumber")
                acc_type = str(acc.get("accountType") or acc.get("accountTypeCode") or "")
                bank_name = acc.get("bankName", "")
                branch_name = acc.get("branchName", "")
                ifsc = acc.get("ifscCode", "")

                if not acc_no or not acc_type:
                    continue

                tx_url = "https://egramswaraj.gov.in/meri_panchayat/api/prd/gp/v1/account/getTransactionDetails"
                payload = {
                    "accountNo": acc_no,
                    "accountType": acc_type,
                    "fYear": FIN_YEAR,
                    "limit": 10000,
                    "localBodyCode": int(gp_code),
                    "localbodyTypeCode": 3,
                    "skip": 0,
                    "stateId": STATE_ID,
                }
                try:
                    tx_json = session.post(tx_url, json=payload, timeout=30).json()
                    tx_list = extract_list(tx_json)
                except Exception as e:
                    print(f"  [!] getTransactionDetails failed for {gp_name} ({acc_no}): {e}")
                    continue

                for tx in tx_list:
                    row = {
                        "fin_year": FIN_YEAR,
                        "district_code": DISTRICT_ID,
                        "district_name": "Nizamabad",
                        "block_code": block_code,
                        "block_name": block_name,
                        "gp_code": gp_code,
                        "gp_name": gp_name,
                        "bank_name": bank_name,
                        "branch_name": branch_name,
                        "ifsc_code": ifsc,
                        "account_no": acc_no,
                        "account_type": acc_type,
                    }
                    row.update(tx)
                    all_rows.append(row)

            print(f"  {gp_name} ({gp_code}): {len(accounts)} accounts | cumulative rows: {len(all_rows)}")
            time.sleep(0.15)

        # Save incremental checkpoint after every block
        if all_rows:
            pd.DataFrame(all_rows).to_csv(output_csv, index=False)

    print(f"\nCompleted! Saved {len(all_rows)} rows to: {output_csv}")


if __name__ == "__main__":
    fetch_nizamabad_transactions()