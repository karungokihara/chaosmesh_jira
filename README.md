# Chaos Mesh AI Jira Bridge

This script connects Kubernetes/Chaos Mesh failures to AI analysis and Jira ticket automation.

## Workflow

Chaos Mesh experiment runs  
↓  
Pod becomes unhealthy or steady state is compromised  
↓  
Script collects logs, pod descriptions, events, and Chaos Mesh experiment status  
↓  
Evidence is sent to OpenAI  
↓  
AI generates root cause, fix, and dramatic Jira title  
↓  
Jira ticket is created automatically  

## Files

- `chaos_jira_bridge.py` - main bridge script
- `.env` - secrets and configuration
- `requirements.txt` - Python dependencies

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt



Configure

Edit .env:

TARGET_NAMESPACE=otel-demo
OPENAI_API_KEY=your_openai_key
JIRA_BASE_URL=https://your-domain.atlassian.net
JIRA_EMAIL=your-email@example.com
JIRA_API_TOKEN=your_jira_token
JIRA_PROJECT_KEY=OPS
JIRA_ISSUE_TYPE=Task
Run
python chaos_jira_bridge.py
Test Demo

Run a Chaos Mesh experiment, for example DNSChaos or StressChaos, against otel-demo.

Then check:

kubectl get pods -n otel-demo

If a pod enters CrashLoopBackOff, Error, Pending, or high restart count, the bridge will collect evidence and create a Jira ticket.

Useful Verification Commands
kubectl get pods -n otel-demo
kubectl get stresschaos,podchaos,networkchaos,dnschaos -A
kubectl get events -n otel-demo --sort-by=.lastTimestamp
kubectl get results -n k8sgpt-operator-system
Demo Explanation

This is not replacing Robusta or K8sGPT. Robusta continues sending Telegram alerts, while this bridge creates Jira tickets with AI-generated diagnosis and remediation guidance.


---

## Start with this command

```bash
python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt

Then edit .env, then run:

python chaos_jira_bridge.py

