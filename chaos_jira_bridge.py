import os
import time
import json
import tempfile
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from kubernetes import client, config
from openai import OpenAI


load_dotenv()

TARGET_NAMESPACE = os.getenv("TARGET_NAMESPACE", "otel-demo")
KUBE_CONTEXT = os.getenv("KUBE_CONTEXT") or None

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "").rstrip("/")
JIRA_EMAIL = os.getenv("JIRA_EMAIL")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN")
JIRA_PROJECT_KEY = os.getenv("JIRA_PROJECT_KEY")
JIRA_ISSUE_TYPE = os.getenv("JIRA_ISSUE_TYPE", "Task")
ATTACH_RAW_LOGS = os.getenv("ATTACH_RAW_LOGS", "false").lower() == "true"

CHAOS_GROUP = "chaos-mesh.org"
CHAOS_VERSION = "v1alpha1"

CHAOS_PLURALS = [
    "podchaos",
    "networkchaos",
    "dnschaos",
    "stresschaos",
    "httpchaos",
    "timechaos",
    "iochaos",
]

BAD_POD_REASONS = {
    "CrashLoopBackOff",
    "Error",
    "ImagePullBackOff",
    "CreateContainerConfigError",
    "CreateContainerError",
    "RunContainerError",
    "Pending",
}

seen_fingerprints = set()


def load_kube():
    try:
        config.load_kube_config(context=KUBE_CONTEXT)
        print("Loaded local kubeconfig")
    except Exception:
        config.load_incluster_config()
        print("Loaded in-cluster config")


def now():
    return datetime.now(timezone.utc).isoformat()


def get_bad_pods(v1):
    bad = []

    pods = v1.list_namespaced_pod(TARGET_NAMESPACE).items

    for pod in pods:
        pod_name = pod.metadata.name
        phase = pod.status.phase

        if phase in {"Failed", "Pending", "Unknown"}:
            bad.append((pod_name, phase))

        statuses = pod.status.container_statuses or []
        for status in statuses:
            waiting = status.state.waiting if status.state else None
            if waiting and waiting.reason in BAD_POD_REASONS:
                bad.append((pod_name, waiting.reason))

            if status.restart_count and status.restart_count >= 3:
                bad.append((pod_name, f"HighRestartCount:{status.restart_count}"))

    return list(set(bad))


def get_chaos_experiments(custom_api):
    experiments = []

    for plural in CHAOS_PLURALS:
        try:
            result = custom_api.list_cluster_custom_object(
                group=CHAOS_GROUP,
                version=CHAOS_VERSION,
                plural=plural,
            )

            for item in result.get("items", []):
                metadata = item.get("metadata", {})
                status = item.get("status", {})
                spec = item.get("spec", {})

                experiments.append({
                    "kind": item.get("kind", plural),
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "status": status,
                    "spec": spec,
                })

        except Exception as e:
            print(f"Skipping {plural}: {e}")

    return experiments


def collect_pod_logs(v1, pod_name):
    try:
        return v1.read_namespaced_pod_log(
            name=pod_name,
            namespace=TARGET_NAMESPACE,
            tail_lines=100,
            timestamps=True,
        )
    except Exception as e:
        return f"Could not fetch logs for {pod_name}: {e}"


def collect_pod_description(v1, pod_name):
    try:
        pod = v1.read_namespaced_pod(name=pod_name, namespace=TARGET_NAMESPACE)
        return pod.to_str()
    except Exception as e:
        return f"Could not describe pod {pod_name}: {e}"


def collect_events(v1):
    try:
        events = v1.list_namespaced_event(TARGET_NAMESPACE).items
        sorted_events = sorted(
            events,
            key=lambda e: e.last_timestamp or e.event_time or e.metadata.creation_timestamp,
        )

        lines = []
        for e in sorted_events[-30:]:
            lines.append(
                f"{e.last_timestamp} | {e.type} | {e.reason} | "
                f"{e.involved_object.kind}/{e.involved_object.name} | {e.message}"
            )
        return "\n".join(lines)

    except Exception as e:
        return f"Could not fetch events: {e}"


def build_evidence(v1, custom_api, bad_pods):
    chaos = get_chaos_experiments(custom_api)
    events = collect_events(v1)

    pod_evidence = {}

    for pod_name, reason in bad_pods:
        pod_evidence[pod_name] = {
            "reason": reason,
            "logs": collect_pod_logs(v1, pod_name),
            "description": collect_pod_description(v1, pod_name),
        }

    evidence = {
        "timestamp": now(),
        "target_namespace": TARGET_NAMESPACE,
        "bad_pods": [{"pod": p, "reason": r} for p, r in bad_pods],
        "chaos_experiments": chaos,
        "events": events,
        "pod_evidence": pod_evidence,
    }

    return evidence


def ask_ai(evidence):
    client_ai = OpenAI(api_key=OPENAI_API_KEY)

    prompt = f"""
You are analyzing a Kubernetes Chaos Mesh demo failure.

Create a Jira-ready incident report.

Return valid JSON only with these fields:
- title: short dramatic Jira title with one emoji
- root_cause: clear explanation
- technical_fix: practical fix steps
- impact: what was affected
- evidence_summary: short summary of logs/events/chaos status
- jira_description: full Jira ticket description in markdown

Evidence:
{json.dumps(evidence, indent=2)[:50000]}
"""

    response = client_ai.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": "You are a Kubernetes SRE and Chaos Engineering assistant."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.4,
    )

    text = response.choices[0].message.content.strip()

    try:
        return json.loads(text)
    except Exception:
        return {
            "title": "🚨 Kubernetes Chaos Failure Detected",
            "root_cause": "AI response could not be parsed as JSON.",
            "technical_fix": "Review collected logs, events, and Chaos Mesh experiment status.",
            "impact": "One or more Kubernetes workloads became unhealthy.",
            "evidence_summary": text,
            "jira_description": text,
        }


def create_jira_ticket(ai_result, evidence):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue"

    description_text = ai_result.get("jira_description", "No description generated.")

    payload = {
        "fields": {
            "project": {"key": JIRA_PROJECT_KEY},
            "summary": ai_result.get("title", "🚨 Chaos Mesh Failure Detected"),
            "issuetype": {"name": JIRA_ISSUE_TYPE},
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {
                                "type": "text",
                                "text": description_text[:30000],
                            }
                        ],
                    }
                ],
            },
        }
    }

    response = requests.post(
        url,
        auth=(JIRA_EMAIL, JIRA_API_TOKEN),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        json=payload,
        timeout=30,
    )

    if response.status_code not in (200, 201):
        raise RuntimeError(f"Jira ticket creation failed: {response.status_code} {response.text}")

    issue = response.json()
    issue_key = issue["key"]

    if ATTACH_RAW_LOGS:
        attach_logs(issue_key, evidence)

    return issue_key


def attach_logs(issue_key, evidence):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{issue_key}/attachments"

    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".json") as f:
        json.dump(evidence, f, indent=2)
        file_path = f.name

    with open(file_path, "rb") as f:
        response = requests.post(
            url,
            auth=(JIRA_EMAIL, JIRA_API_TOKEN),
            headers={"X-Atlassian-Token": "no-check"},
            files={"file": ("raw-k8s-chaos-evidence.json", f, "application/json")},
            timeout=30,
        )

    if response.status_code not in (200, 201):
        print(f"Attachment failed: {response.status_code} {response.text}")


def fingerprint(bad_pods):
    return "|".join(sorted([f"{p}:{r}" for p, r in bad_pods]))


def main():
    load_kube()

    v1 = client.CoreV1Api()
    custom_api = client.CustomObjectsApi()

    print("Chaos Jira Bridge started")
    print(f"Watching namespace: {TARGET_NAMESPACE}")

    while True:
        try:
            bad_pods = get_bad_pods(v1)

            if bad_pods:
                fp = fingerprint(bad_pods)

                if fp not in seen_fingerprints:
                    seen_fingerprints.add(fp)

                    print(f"Failure detected: {bad_pods}")
                    evidence = build_evidence(v1, custom_api, bad_pods)

                    print("Sending evidence to AI...")
                    ai_result = ask_ai(evidence)

                    print("Creating Jira ticket...")
                    issue_key = create_jira_ticket(ai_result, evidence)

                    print(f"Created Jira ticket: {issue_key}")
                else:
                    print("Failure already reported, skipping duplicate.")

            else:
                print("No unhealthy pods detected.")

        except Exception as e:
            print(f"Bridge error: {e}")

        time.sleep(30)


if __name__ == "__main__":
    main()