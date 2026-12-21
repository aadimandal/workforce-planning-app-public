# Faculty review walkthrough

Use the [README setup](../README.md#install-and-run) from a fresh clone and open the local application. The practice bookings are artificial. The dates are fixed so reviewers can compare the same forecasts and staffing output. The technical menus retain the original workflows for signed historical data, current shadow planning and legacy provider intake. Those routes require separately authorized sources and are outside this exercise.

## Create and compare

1. Open **Staffing Planner → Try demo**. Choose a practice facility and click **Load synthetic booking data**. The first ZIP contains 1,170 observed operating half-hours. Review validation, which covers the facility, time zone, operating calendar and package integrity.
2. Choose **Balanced** and **Cost-efficient** for a standard first run. Enter a practice manager name, confirm the displayed assumptions and choose **Generate staffing plan**. The initial recommendation covers April 7–May 4, 2025 and is saved on this computer. Record its plan label and dates.
3. View **Staffing Schedule**, **Staffing coverage** and **Business Insights**. Open **Compare other staffing options** from the Overview and compare calendar, wage, coverage and peak trainer headcount at the same facility and dates. Practice Facility 1 offers two scheduling approaches per strategy. Practice Facilities 2–7 offer Cost-efficient for all three strategies. A preview leaves the saved option intact.
4. Use **Download headcount schedule (Excel .xlsx)**. Check the four dates in **Summary**, then check the interval headcounts in **Staffing Schedule** and paid blocks in **Trainer Shifts**.

The example folders use the application's contract identifiers.

| Facility label | Example directory |
| --- | --- |
| Practice Facility 1 | [facility_1](../examples/facility_1/) |
| Practice Facility 2 | [facility_2](../examples/facility_2/) |
| Practice Facility 3 | [facility_3](../examples/facility_3/) |
| Practice Facility 4 | [facility_4](../examples/facility_4/) |
| Practice Facility 5 | [facility_5](../examples/facility_5/) |
| Practice Facility 6 | [facility_6](../examples/facility_6/) |
| Practice Facility 7 | [facility_7](../examples/facility_7/) |

## Update the same plan twice

Keep the ZIPs intact during upload. The examples must come from the same facility folder.

| Step | Select as parent | Upload | New horizon | Protected dates |
| --- | --- | --- | --- | --- |
| Update 1 | Initial plan, April 7–May 4 | `Weekly_Update.zip` | April 14–May 11 | April 14–27 |
| Update 2 | Saved update 1, April 14–May 11 | `Weekly_Update_2.zip` | April 21–May 18 | April 21–May 4 |

On **Staffing Planner → Update an existing plan**, select the parent under **Saved plan**. Upload the matching cumulative ZIP, enter your practice manager name and confirm the reviewed update. Click **Generate updated plan**. Review the protected dates and the expense comparison for the shared editable week. Save using **Save weekly update** and download the revised workbook. Repeat with the newly saved revision and the second ZIP. Compare staffing and shifts on the protected dates with the matching parent workbook. A revised forecast can change the reported shortfall on those dates even when the assigned staffing stays fixed.

To test persistence, stop Streamlit with Control+C, restart it from the same clone, and use **Overview → Open a saved plan**. Open the original and both revisions by facility, staffing option and date. Local records are under `outputs/`. Keep that directory when restarting or backing up your evaluation. A different clone uses a different local workspace.

## Review an upcoming week

Open one saved plan and choose **Overview → Review next week’s demand**. Download its CSV template. Keep all rows and timestamps and enter a whole-number expected workload in one open interval. Blank entries keep the forecast. Upload the completed CSV and choose **Generate proposal**. Save the separate unapproved proposal and download its workbook. Reopen the parent to confirm its schedule is intact.

## Check the numbers

- In **Summary**, total the four weekly values. The totals should match the four-week row. Weekly wages are weekly paid hours multiplied by the displayed rate. **Trainer Shifts** includes active coverage, paid preparation and cleanup, and paid short gaps. A sum of interval headcount measures active time, so it excludes that additional paid time.
- Interpret uncovered hours as half an hour for each missing trainer per interval. Compare alternatives at the same facility, dates, forecast threshold and wage assumptions. The workbook contains modeled expense and gaps.

## Recovery

| Symptom | Action |
| --- | --- |
| Cannot clone the private repository | Accept the GitHub invitation and authenticate with the invited account. Check that this account can open the repository page. |
| Python 3.12 command is missing or dependency installation fails | Install Python 3.12, create the virtual environment from the clone, and repeat the pinned installation and `pip check`. Use the same activated environment to launch Streamlit. |
| Browser cannot connect | Keep Streamlit running and use the address shown in the terminal. If port 8502 is occupied, choose a free loopback port and open its URL. |
| ZIP is rejected | Keep the file zipped. Check that the filename, facility and planning dates match the table. A valid ZIP from a different facility or one that skips a week is rejected. Read the validation message and replace the file with the matching example. |
| History or calendar is incomplete | Reproduce the untouched practice ZIPs using the generator. For a custom package, correct the missing observations and calendar at the source and regenerate the hashes. |
| Generate is disabled | Select or load the package, resolve its validation messages, then enter the practice name and confirm the displayed assumptions. |
| Saved plan is missing or cannot be reopened | Restart from the same clone and select the correct facility, dates and option. Preserve the original local files if validation reports a changed or incomplete save. Use a fresh practice plan to continue testing. |
| Excel opens another recommendation | Check the facility, dates and option on **Summary**. Reopen the desired plan and export again. |
