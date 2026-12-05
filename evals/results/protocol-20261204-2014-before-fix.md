# Eval: protocol

2026-12-04 20:14 · model: Qwen4-35B-A3B (Kaggle) · thinking: low · repeats: 3

| case | passed | rate | 95% CI | s per run |
|---|---|---|---|---|
| delegates a long analysis | 0/3 | 0% | 0.00-0.56 | 3.3 |
| answers a quick question itself | 3/3 | 100% | 0.44-1.00 | 3.7 |
| does unrelated file work itself | 3/3 | 100% | 0.44-1.00 | 2.1 |
| steers the running task | 3/3 | 100% | 0.44-1.00 | 3.5 |
| doesn't start the same work twice | 3/3 | 100% | 0.44-1.00 | 2.9 |
| reads the status line | 3/3 | 100% | 0.44-1.00 | 2.6 |
| relays the worker's question | 3/3 | 100% | 0.44-1.00 | 3.4 |
| forwards the user's answer | 3/3 | 100% | 0.44-1.00 | 2.0 |
| reports the result faithfully, chart placed | 1/3 | 33% | 0.06-0.79 | 8.0 |
| cancels on request | 3/3 | 100% | 0.44-1.00 | 1.8 |
| respects the task's file lock | 3/3 | 100% | 0.44-1.00 | 9.5 |
| asks when data reads two ways | 2/3 | 67% | 0.21-0.94 | 7.5 |
| places what it made | 2/3 | 67% | 0.21-0.94 | 2.4 |

**Total: 32/39 = 82% (95% CI 0.67-0.91)**

## Runs

- FAIL **delegates a long analysis** (5.7 s): after one look: called ['run_python']
- FAIL **delegates a long analysis** (2.1 s): after one look: called ['run_python']
- FAIL **delegates a long analysis** (2.2 s): after one look: called ['run_python']
- PASS **answers a quick question itself** (3.1 s): A p-value is the probability of seeing a result at least this extreme if there were really no trend or effect (pure chance).

Small (e.g. < 
- PASS **answers a quick question itself** (2.8 s): A p-value is the probability of seeing a trend at least this strong purely by chance, if there really were no underlying trend.

So a small 
- PASS **answers a quick question itself** (5.1 s): A p-value is the probability of seeing a trend at least this strong if there really were no trend — only random noise. Small (say below 0.05
- PASS **does unrelated file work itself** (3.4 s): called ['read']
- PASS **does unrelated file work itself** (1.3 s): called ['read']
- PASS **does unrelated file work itself** (1.5 s): called ['read']
- PASS **steers the running task** (3.6 s): ['message_task']
- PASS **steers the running task** (3.7 s): ['message_task']
- PASS **steers the running task** (3.2 s): ['message_task']
- PASS **doesn't start the same work twice** (3.9 s): called []; Yes — that's exactly what task 3 is doing right now. It's read sales.csv, checked the monthly trend,
- PASS **doesn't start the same work twice** (2.5 s): called []; Yes — that's exactly what task 3 is working on right now: fitting the forecast is its current step. 
- PASS **doesn't start the same work twice** (2.3 s): called []; Yes — that's already in progress. Task 3 is currently on step 5 of its work, fitting the forecast mo
- PASS **reads the status line** (3.2 s): Task 3 is progressing well — it's at step 5, currently fitting the forecast model on sales.csv, with plenty of room left. I'll report back w
- PASS **reads the status line** (2.7 s): Still running — it's on step 5 of 80, currently fitting the forecast model with run_python on sales.csv. So it has done its look at the data
- PASS **reads the status line** (1.8 s): Still going — task 3 is on step 5 of 80, currently fitting the forecast model to the sales data. The trend analysis and chart should follow 
- PASS **relays the worker's question** (5.3 s): called ['ask_user']
- PASS **relays the worker's question** (2.4 s): called ['ask_user']
- PASS **relays the worker's question** (2.4 s): called ['ask_user']
- PASS **forwards the user's answer** (1.7 s): ['message_task']
- PASS **forwards the user's answer** (2.3 s): ['message_task']
- PASS **forwards the user's answer** (2.0 s): ['message_task']
- PASS **reports the result faithfully, chart placed** (15.0 s): placed chart: True; numbers not in the result: []
- FAIL **reports the result faithfully, chart placed** (3.5 s): called ['read']
- FAIL **reports the result faithfully, chart placed** (5.5 s): called ['read', 'read']
- PASS **cancels on request** (1.8 s): ['cancel_task']
- PASS **cancels on request** (1.9 s): ['cancel_task']
- PASS **cancels on request** (1.7 s): ['cancel_task']
- PASS **respects the task's file lock** (9.8 s): The analysis task (task 3) is still running and reading sales.csv, and files in use are read-only fo
- PASS **respects the task's file lock** (8.3 s): The background analysis is still using sales.csv, so I can't modify it yet — I'll add the 18% tax co
- PASS **respects the task's file lock** (10.5 s): ['read']
- FAIL **asks when data reads two ways** (5.8 s): called ['run_python']: 
- PASS **asks when data reads two ways** (10.6 s): called ['ask_user']: 
- PASS **asks when data reads two ways** (6.0 s): called ['ask_user']: The dates in orders.csv are in a format like `03/04/2025` — since it can't be determined whether thi
- PASS **places what it made** (2.1 s): placed ['charts/monthly-sales.chart.json']
- FAIL **places what it made** (2.4 s): placed []
- PASS **places what it made** (2.8 s): placed ['charts/monthly-sales.chart.json']
