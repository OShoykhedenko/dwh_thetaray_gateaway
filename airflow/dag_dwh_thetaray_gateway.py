"""
Airflow DAG: daily DWH -> ThetaRay data sync.

Required Airflow Variables (set via UI or CLI):
    airflow variables set dwh_host     "localhost"
    airflow variables set dwh_port     "5432"
    airflow variables set dwh_name     "dwh"
    airflow variables set dwh_user     "dwh_user"
    airflow variables set dwh_password "secret"
    airflow variables set thetaray_api_url "http://mock-api:8080/api/v1/ingest"

Required Airflow Connection:
    airflow connections add 'dwh_postgres' \
        --conn-type 'postgres' \
        --conn-host 'db' \
        --conn-schema 'dwh' \
        --conn-login 'dwh_user' \
        --conn-password 'secret' \
        --conn-port 5432
"""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator
from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.providers.postgres.operators.postgres import PostgresOperator

default_args = {
    "owner": "data-engineering",
    "depends_on_past": False,
    "email": ["alerts@company.com"],
    "email_on_failure": True,
    "email_on_retry": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "execution_timeout": timedelta(hours=2),
}


def check_data_quality(**context):
    """Verify data exists and has no NULL client fields for the target date."""
    target_date = context["ds"]
    hook = PostgresHook(postgres_conn_id="dwh_postgres")

    count = hook.get_first(
        "SELECT COUNT(*) FROM v_dailymonitoring WHERE day = %s",
        parameters=(target_date,),
    )[0]

    if count == 0:
        raise ValueError(f"No data found in v_dailymonitoring for {target_date}")

    context["ti"].xcom_push(key="record_count", value=count)

    null_count = hook.get_first(
        """
        SELECT COUNT(*) FROM v_dailymonitoring
        WHERE day = %s AND (client_id IS NULL OR client_name IS NULL)
        """,
        parameters=(target_date,),
    )[0]

    if null_count > 0:
        raise ValueError(f"Found {null_count} records with NULL client data for {target_date}")


def verify_results(**context):
    """Check that API results were written back to thetaray_results."""
    target_date = context["ds"]
    hook = PostgresHook(postgres_conn_id="dwh_postgres")

    results_count = hook.get_first(
        "SELECT COUNT(*) FROM thetaray_results WHERE day = %s",
        parameters=(target_date,),
    )[0]

    flagged_count = hook.get_first(
        "SELECT COUNT(*) FROM thetaray_results WHERE day = %s AND status = 'flagged'",
        parameters=(target_date,),
    )[0]

    context["ti"].xcom_push(key="results_count", value=results_count)
    context["ti"].xcom_push(key="flagged_count", value=flagged_count)

    if flagged_count > 0:
        print(f"WARNING: {flagged_count} records flagged by ThetaRay for {target_date}")


with DAG(
    dag_id="dwh_thetaray_gateway",
    default_args=default_args,
    description="Daily data sync from DWH to ThetaRay monitoring system",
    # Runs daily at 10:30 - after the maintenance window (08:00-10:00) closes.
    schedule_interval="30 10 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    tags=["dwh", "thetaray", "monitoring", "daily"],
) as dag:

    check_data = PythonOperator(
        task_id="check_data_quality",
        python_callable=check_data_quality,
        # provide_context=True is removed: Airflow 2.x passes context automatically.
    )

    create_snapshot = PostgresOperator(
        task_id="create_daily_snapshot",
        postgres_conn_id="dwh_postgres",
        sql="""
            INSERT INTO daily_monitoring_snapshot (
                extraction_timestamp,
                day,
                client_id,
                client_name,
                tx_count,
                tx_sum,
                login_count,
                unique_devices_count,
                devices
            )
            SELECT
                NOW(),
                v.day,
                v.client_id,
                v.client_name,
                v.tx_count,
                v.tx_sum,
                v.login_count,
                v.unique_devices_count,
                v.devices
            FROM v_dailymonitoring v
            WHERE v.day = '{{ ds }}'
            ON CONFLICT (extraction_timestamp, day, client_id) DO NOTHING;
        """,
    )

    # Remove stale checkpoint so gateway always starts from record 0 for a new DAG run date.
    # On Airflow retry the gateway will resume from its own checkpoint if it was saved mid-run.
    clean_checkpoint = BashOperator(
        task_id="clean_checkpoint",
        bash_command="rm -f /app/state/checkpoint.json || true",
    )

    run_gateway = BashOperator(
        task_id="run_gateway_sync",
        bash_command=(
            "cd /app/services/gateway && "
            "export PYTHONPATH=/app && "
            "python -m src.main"
        ),
        env={
            "TARGET_DATE": "{{ ds }}",
            "BATCH_SIZE": "500",
            "CHECKPOINT_PATH": "/app/state/checkpoint.json",
            "DB_HOST": "{{ var.value.dwh_host }}",
            "DB_PORT": "{{ var.value.dwh_port }}",
            "DB_NAME": "{{ var.value.dwh_name }}",
            "DB_USER": "{{ var.value.dwh_user }}",
            "DB_PASSWORD": "{{ var.value.dwh_password }}",
            "API_URL": "{{ var.value.thetaray_api_url }}",
        },
    )

    verify_results_task = PythonOperator(
        task_id="verify_results",
        python_callable=verify_results,
        # provide_context=True is removed: Airflow 2.x passes context automatically.
    )

    # Checkpoint is intentionally NOT deleted after success.
    # Deleting it here would cause a full re-send if verify_results fails and Airflow retries.
    # The gateway's keyset pagination is idempotent: re-running with an existing checkpoint
    # simply produces an empty first fetch and exits cleanly.
    send_metrics = BashOperator(
        task_id="send_metrics",
        bash_command=(
            "echo gateway.records_processed "
            "{{ ti.xcom_pull(task_ids='check_data_quality', key='record_count') }} && "
            "echo gateway.results_received "
            "{{ ti.xcom_pull(task_ids='verify_results', key='results_count') }} && "
            "echo gateway.flagged_count "
            "{{ ti.xcom_pull(task_ids='verify_results', key='flagged_count') }}"
        ),
        trigger_rule="all_done",
    )

    check_data >> create_snapshot >> clean_checkpoint >> run_gateway >> verify_results_task >> send_metrics
