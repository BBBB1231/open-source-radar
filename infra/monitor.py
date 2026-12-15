"""Create project-only CloudWatch alarm and metric filters after host install."""
import boto3

def main():
    logs = boto3.client("logs", region_name="us-east-1")
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-1")
    for group in ("/radar/web", "/radar/jobs"):
        try:
            logs.create_log_group(logGroupName=group, tags={"Project": "open-source-radar"})
        except logs.exceptions.ResourceAlreadyExistsException:
            pass
        logs.put_retention_policy(logGroupName=group, retentionInDays=7)
    logs.put_metric_filter(logGroupName="/radar/web", filterName="RadarAPIError",
        filterPattern='"Radar index unavailable"', metricTransformations=[{
            "metricName": "APIError", "metricNamespace": "OpenSourceRadar",
            "metricValue": "1", "defaultValue": 0}])
    # This records failures in the console only; no SNS recipient is configured.
    # The report must not claim that an operator receives notifications.
    cloudwatch.put_metric_alarm(AlarmName="radar-job-failure", Namespace="OpenSourceRadar",
        MetricName="JobFailure", Dimensions=[{"Name": "Project", "Value": "open-source-radar"}],
        Statistic="Sum", Period=60, EvaluationPeriods=1, Threshold=1,
        ComparisonOperator="GreaterThanOrEqualToThreshold", TreatMissingData="notBreaching",
        AlarmDescription="Failed Radar jobs; view /radar/jobs. No notification recipient configured.")
    # Missing daily heartbeats are monitored only during expected running periods.
    # Scheduled lab downtime must not be presented as 24/7 availability.
    print("Configured 7-day logs, API error metric filter and failed-job alarm")

if __name__ == "__main__":
    main()
