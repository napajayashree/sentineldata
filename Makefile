.PHONY: install test scenarios dashboard live data train evaluate replay results

install:      ## everything needed to run locally
	pip install -r requirements-dev.txt -e .
test:         ## lint and tests (about a minute)
	ruff check . && ruff format --check . && cfn-lint template.yaml && pytest -q
scenarios:    ## 14 end-to-end failure scenarios on the bundled sample
	python scripts/run_scenarios.py
dashboard:    ## the recorded three-month run
	streamlit run dashboard/app.py
live:         ## API for a dashboard whose buttons work (see README)
	python -m sentineldata.local.server
data:         ## download 85 MB of trip records and cut them into batches
	python scripts/prepare_data.py
train:
	python scripts/train.py && python scripts/make_sample.py
evaluate:
	python scripts/evaluate.py
replay:
	python scripts/replay_local.py
results: evaluate scenarios replay   ## regenerate everything in docs/
	python scripts/source_defect.py
	python scripts/estimate_cost.py
	python scripts/run_sql.py
	python scripts/make_charts.py
