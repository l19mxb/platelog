# Activity logs

Admin activity is under **System**. Account activity is under **User accounts**. Delivery activity is under **Alarm rules**.

- Use **Activity search** to choose a period, or **Last…** with an amount and minutes, hours or days.
- Browse the latest **100 matching events**, with **25 per page**.
- Use **Export activity CSV** to download the selected period. Exports can include older available entries beyond the 100 shown, up to **10,000 events**. Choose a shorter period if the limit is reached.
- Times use the time zone selected in **System**. CSV times retain seconds and the UTC offset in ISO 8601 format; the page keeps its human-readable date/time.

Recent Delivery Activity shows rule matches, delivery attempts and faults. Log-only matches appear as **Would send**. Routine nonmatches and source-disabled or excluded-Tester decisions are hidden. This changes the display, not the recorded alarm decisions or rule execution.

Delivery browsing and CSV exports use the **live delivery log**. Archived delivery logs are excluded. Vehicle archives remain available through Historic Search and vehicle exports.

Activity CSV files contain operational records. They omit stored passwords, password verifiers, session tokens and unused delivery metadata.

CSV files append **Event ID** for Admin/account records or **Passage ID** for delivery records, so events can be distinguished and correlated even within the same displayed minute.
