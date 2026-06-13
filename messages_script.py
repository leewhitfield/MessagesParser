#!/usr/bin/env python3
import argparse
import csv
import plistlib
import re
import sqlite3
from datetime import datetime


QUERY = """
SELECT
    m.ROWID AS "Message Row ID",

    datetime(m.date / 1000000000 + 978307200, 'UNIXEPOCH', 'localtime') AS "Message Time",
    datetime(NULLIF(m.date_edited, 0) / 1000000000 + 978307200, 'UNIXEPOCH', 'localtime') AS "Edit Time",

    CASE WHEN crmj.message_id IS NOT NULL THEN 'Yes' ELSE '' END AS "In Deleted Folder",
    datetime(NULLIF(crmj.delete_date, 0) / 1000000000 + 978307200, 'UNIXEPOCH', 'localtime') AS "Deleted Time",

    CASE WHEN m.is_from_me = 1 THEN 'Me' ELSE h.id END AS "From",

    reply_target.ROWID AS "Response to Row ID",

    CASE WHEN m.thread_originator_guid IS NOT NULL THEN 'Yes' ELSE '' END AS "Inline Reply",
    thread_target.ROWID AS "Inline Reply To Row ID",

    target.ROWID AS "Reaction to Row ID",

    CASE m.associated_message_type
        WHEN 2000 THEN 'Loved'
        WHEN 2001 THEN 'Liked'
        WHEN 2002 THEN 'Disliked'
        WHEN 2003 THEN 'Laughed'
        WHEN 2004 THEN 'Emphasized'
        WHEN 2005 THEN 'Questioned'
        WHEN 2006 THEN 'Custom Emoji'
        ELSE ''
    END AS "Reaction",

    m.associated_message_emoji AS "Reaction Emoji",

    m.text AS "Message Text",
    m.attributedBody AS attributedBody_blob,
    m.message_summary_info AS message_summary_info_blob,

    GROUP_CONCAT(att.filename, ' | ') AS attachment_locations

FROM message m

LEFT JOIN handle h
    ON m.handle_id = h.ROWID

LEFT JOIN message reply_target
    ON m.reply_to_guid = reply_target.guid

LEFT JOIN message thread_target
    ON m.thread_originator_guid = thread_target.guid

LEFT JOIN message target
    ON (
        CASE
            WHEN m.associated_message_guid LIKE 'p:%/%'
                THEN substr(m.associated_message_guid, instr(m.associated_message_guid, '/') + 1)
            ELSE m.associated_message_guid
        END
    ) = target.guid

LEFT JOIN message_attachment_join maj
    ON m.ROWID = maj.message_id

LEFT JOIN attachment att
    ON maj.attachment_id = att.ROWID

LEFT JOIN chat_recoverable_message_join crmj
    ON m.ROWID = crmj.message_id

GROUP BY m.ROWID

ORDER BY m.date DESC;
"""


def fix_text(s):
    if not s:
        return ""

    replacements = {
        "‚Äô": "’",
        "‚Äú": "“",
        "‚Äù": "”",
        "‚Äì": "–",
        "‚Äî": "—",
        "‚Ä¶": "…",
        "â€™": "’",
        "â€œ": "“",
        "â€": "”",
        "â€“": "–",
        "â€”": "—",
        "â€¦": "…",
    }

    for bad, good in replacements.items():
        s = s.replace(bad, good)

    return s


def extract_nsattributed_strings(blob):
    if not blob:
        return []

    results = []
    marker = b"NSString"
    pos = 0

    while True:
        p = blob.find(marker, pos)
        if p == -1:
            break

        search_start = p + len(marker)
        pref = blob.find(b"\x01+", search_start, search_start + 120)

        if pref == -1:
            pos = search_start
            continue

        i = pref + 2

        try:
            first = blob[i]

            if first == 0x81:
                length = blob[i + 1]
                start = i + 3
            elif first == 0x82:
                length = (blob[i + 1] << 8) | blob[i + 2]
                start = i + 4
            else:
                length = first
                start = i + 1

            raw = blob[start:start + length]
            text = fix_text(raw.decode("utf-8", errors="replace"))

            if text and text not in results:
                results.append(text)

        except Exception:
            pass

        pos = search_start

    return results


def extract_file_transfer_guids(blob):
    if not blob:
        return []

    found = []
    for match in re.findall(rb"at_\d+_[A-Fa-f0-9-]{36}", blob):
        value = match.decode("utf-8", errors="replace")
        if value not in found:
            found.append(value)

    return found


def mac_absolute_to_local_string(value):
    if value in ("", None):
        return ""

    try:
        unix_ts = float(value) + 978307200
        return datetime.fromtimestamp(unix_ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def parse_message_summary_info(blob):
    result = {
        "edit_entries": [],
    }

    if not blob:
        return result

    try:
        obj = plistlib.loads(blob)
    except Exception:
        return result

    if isinstance(obj, dict) and "ec" in obj:
        ec = obj.get("ec", {})
        if isinstance(ec, dict):
            for part_key, entries in ec.items():
                if not isinstance(entries, list):
                    continue

                for entry in entries:
                    if not isinstance(entry, dict):
                        continue

                    text_blob = entry.get("t")
                    edit_time = entry.get("d")
                    strings = extract_nsattributed_strings(text_blob)
                    text = " ".join(strings).strip()

                    if text:
                        result["edit_entries"].append({
                            "part": str(part_key),
                            "time_raw": edit_time,
                            "time": mac_absolute_to_local_string(edit_time),
                            "text": text,
                        })

        result["edit_entries"].sort(
            key=lambda x: float(x["time_raw"]) if x["time_raw"] not in ("", None) else -1
        )

    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("chat_db", help="Path to chat.db")
    parser.add_argument("output_csv", help="Output CSV path")
    args = parser.parse_args()

    con = sqlite3.connect(args.chat_db)
    con.row_factory = sqlite3.Row

    with open(args.output_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = None

        for row in con.execute(QUERY):
            out = {}

            for key in row.keys():
                if key not in ("attributedBody_blob", "message_summary_info_blob"):
                    out[key] = row[key]

            attributed_strings = extract_nsattributed_strings(row["attributedBody_blob"])
            file_transfer_guids = extract_file_transfer_guids(row["attributedBody_blob"])
            summary = parse_message_summary_info(row["message_summary_info_blob"])
            edit_entries = summary["edit_entries"]

            out["Parsed Attributed Body"] = " | ".join(attributed_strings)

            if file_transfer_guids and not out.get("attachment_locations"):
                out["Attachment Status"] = "Attachment not available"
            else:
                out["Attachment Status"] = ""

            out["Edit Version Count"] = len(edit_entries)
            out["Original / Earliest Edit Text"] = edit_entries[0]["text"] if edit_entries else ""
            out["Original / Earliest Edit Time"] = edit_entries[0]["time"] if edit_entries else ""

            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(out.keys()))
                writer.writeheader()

            writer.writerow(out)

    con.close()


if __name__ == "__main__":
    main()
