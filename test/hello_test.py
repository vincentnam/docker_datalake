from datetime import datetime

from airflow.sdk import dag, task


@dag(dag_id="airflow-test__hello", schedule=None, start_date=datetime(2026, 1, 1), catchup=False)
def hello():
    @task
    def say():
        print("hello airflow-test")

    say()


hello()