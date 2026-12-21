# Recurring analyses and reusable results

English | [한국어](workflows.ko.md)

## Choose how a run starts

Open a chat, choose **Schedule**, and enter the instructions to run. Select a daily or weekly recurrence, or a monthly day from 1 to 31. If that day does not exist in a month, the schedule uses the last day of that month. The following month uses the original choice. Times use the selected local time zone.

- **Linked schedule** is the default. Each request uses the chat context and its current tool selections. The schedule stops at chat expiry. Automatic runs do not renew the chat.
- **Independent workflow** retains the title, prompt and chosen tool settings after the original chat expires. Each occurrence opens a private chat with standard 30-day retention and no previous conversation. Include file paths and all necessary instructions in the prompt. Access to tools and runtime profiles is resolved when a request enters the queue. After chat expiry, edit the workflow on **Scheduled runs** or reset its saved selections to site defaults.

To update a report, publish it first and opt into refreshing that publication. A successful result with a report and no pending question updates the original publication for its current readers. Unpublishing a report stops refreshes. The workflow cannot recreate the publication.

## Control repeated work

- Enter an exact workspace path such as `reports/sales.csv` to watch a file. A scheduled run needs that file to exist. After a successful completed analysis, the next scheduled check compares its version with the actual input version recorded at worker start. Re-uploading identical bytes as a new version can trigger another run.
- **Run now** reuses the saved instructions immediately, bypassing the file change check. Normal queue, quota and access checks still apply.
- Optional retry queues one more attempt five minutes after failure. Turn it on only for repeatable operations. External actions may already have taken effect. Canceled requests are not retried.
- Overlapping requests are skipped, and missed occurrences are combined into one. Only one schedule is stored per source chat. Stopping removes future scheduling, including pending retries. Cancel already queued or running requests separately.
- Losing workspace analysis permission removes the schedule. Deleting a workspace removes its workflows.

## Compare and reuse results

In **Run file details**, open **Version history** for a text result or saved Markdown, HTML or report preview. Choose two entries from the same path and chat, then select **Compare**. Structured reports include changes to table values and chart settings. HTML and Markdown are displayed as escaped source. The comparison shows up to 60 recent entries through the selected turn, with UTF-8 previews up to 256 KiB and line comparisons up to 2,000 lines.

Only the original chat owner can inspect that chat's retained input text, excluding inherited turns. Other readers can compare already accessible previews and current results. Old output downloads still require an exact match at the current workspace path. A retained preview may differ from the original output file.

Editors can save the selected **After** version as a new workspace file and reference it in another chat. Pick a new path. Existing files cannot be overwritten, and storage limits apply.
