"""
Canonical William Chiro reference rows, transcribed from the supplied
"William_Chiro_Attendance_Report (Oct - Nov).pdf" (User ID 20).

One entry per calendar day: (check-in times, check-out times, arrival cell,
record-note cell) exactly as printed in the PDF (arrival None == "-").
This is one employee's published report, not a raw device export: it holds no
other employee's punches and no biometric data. The real device files are
never committed.

October 2026  (01 Oct - 31 Oct 2026):
    days with records 25, days without records 6, on-time 18, late 5, punches 37
    as PRINTED (single fixed 08:15 rule). With Attendance Settings (Day/Night
    shifts) the 14 Oct 18:08:02 check-in is a NIGHT-shift arrival (17:30-18:30
    window) and so counts On time: on-time 19, late 4. Nothing else changes.
November 2026 (01 Nov - 26 Nov 2026; the export ends 26 Nov, so 27-30 Nov are
NOT counted as no-record days):
    days with records 16, days without records 10, on-time 8, late 6, punches 28.
"""

OCT_SUMMARY = {"days_with_records": 25, "days_without_records": 6, "on_time": 19, "late": 4, "total_punches": 37}
NOV_SUMMARY = {"days_with_records": 16, "days_without_records": 10, "on_time": 8, "late": 6, "total_punches": 28}

OCT_ROWS = {
    "2026-10-01": (['07:35:24'], ['18:32:11'], 'On time', '-'),
    "2026-10-02": (['07:34:17'], ['18:08:56'], 'On time', '-'),
    "2026-10-03": (['08:04:13'], [], 'On time', 'No check-out'),
    "2026-10-04": ([], [], None, 'No record'),
    "2026-10-05": (['08:03:03'], [], 'On time', 'No check-out'),
    "2026-10-06": (['07:57:34', '19:08:34'], [], 'On time', 'No check-out; Multiple punches'),
    "2026-10-07": (['08:00:16'], ['18:08:45'], 'On time', '-'),
    "2026-10-08": (['07:42:29'], [], 'On time', 'No check-out'),
    "2026-10-09": ([], [], None, 'No record'),
    "2026-10-10": (['07:48:43', '18:29:44'], [], 'On time', 'No check-out; Multiple punches'),
    "2026-10-11": (['08:22:31'], ['18:34:13'], 'Late', '-'),
    "2026-10-12": (['08:02:01'], [], 'On time', 'No check-out'),
    "2026-10-13": (['07:48:50'], [], 'On time', 'No check-out'),
    "2026-10-14": (['18:08:02'], [], 'On time', 'No check-out'),  # Night shift (was Late under the fixed rule)
    "2026-10-15": (['07:42:40'], [], 'On time', 'No check-out'),
    "2026-10-16": (['07:36:15'], ['18:01:31'], 'On time', '-'),
    "2026-10-17": ([], [], None, 'No record'),
    "2026-10-18": ([], [], None, 'No record'),
    "2026-10-19": (['08:15:24'], [], 'Late', 'No check-out'),
    "2026-10-20": ([], [], None, 'No record'),
    "2026-10-21": (['07:58:21'], ['18:05:04'], 'On time', '-'),
    "2026-10-22": (['08:24:37'], ['18:06:55'], 'Late', '-'),
    "2026-10-23": (['07:30:28', '07:47:23'], [], 'On time', 'No check-out; Multiple punches'),
    "2026-10-24": (['07:54:38'], [], 'On time', 'No check-out'),
    "2026-10-25": ([], [], None, 'No record'),
    "2026-10-26": ([], ['19:06:20'], None, 'No check-in'),
    "2026-10-27": (['07:30:03'], ['18:03:12'], 'On time', '-'),
    "2026-10-28": (['07:30:38', '18:25:38'], [], 'On time', 'No check-out; Multiple punches'),
    "2026-10-29": (['07:48:22'], [], 'On time', 'No check-out'),
    "2026-10-30": ([], ['18:45:08'], None, 'No check-in'),
    "2026-10-31": (['09:58:38'], [], 'Late', 'No check-out'),
}

NOV_ROWS = {
    "2026-11-01": ([], [], None, 'No record'),
    "2026-11-02": ([], [], None, 'No record'),
    "2026-11-03": (['16:38:00'], [], 'Late', 'PM check-in; No check-out'),
    "2026-11-04": ([], [], None, 'No record'),
    "2026-11-05": ([], [], None, 'No record'),
    "2026-11-06": ([], ['19:50:27'], None, 'No check-in'),
    "2026-11-07": (['08:56:40', '20:47:36'], [], 'Late', 'No check-out; Multiple punches'),
    "2026-11-08": ([], [], None, 'No record'),
    "2026-11-09": (['07:55:24'], ['19:12:41'], 'On time', '-'),
    "2026-11-10": (['07:54:42'], ['18:40:17'], 'On time', '-'),
    "2026-11-11": (['07:35:43'], ['19:06:34'], 'On time', '-'),
    "2026-11-12": (['07:32:47'], ['18:55:23'], 'On time', '-'),
    "2026-11-13": (['07:56:54'], ['18:57:44'], 'On time', '-'),
    "2026-11-14": ([], [], None, 'No record'),
    "2026-11-15": ([], [], None, 'No record'),
    "2026-11-16": ([], [], None, 'No record'),
    "2026-11-17": (['08:31:34'], ['17:57:15'], 'Late', '-'),
    "2026-11-18": ([], [], None, 'No record'),
    "2026-11-19": (['08:58:20'], ['17:46:36'], 'Late', '-'),
    "2026-11-20": (['08:57:37'], ['17:57:48'], 'Late', '-'),
    "2026-11-21": (['08:24:29'], [], 'Late', 'No check-out'),
    "2026-11-22": ([], [], None, 'No record'),
    "2026-11-23": ([], ['19:05:02'], None, 'No check-in'),
    "2026-11-24": (['07:41:29'], ['18:09:15'], 'On time', '-'),
    "2026-11-25": (['07:20:43', '07:37:58'], ['18:15:07'], 'On time', 'Multiple punches'),
    "2026-11-26": (['07:11:42'], [], 'On time', 'No check-out; Partial day'),
}
