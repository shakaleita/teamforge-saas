"""Isolated API tests using a temporary SQLite database."""
import importlib
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("OWNER_SETUP_TOKEN", "test-only-setup-token-1234567890123")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if "main" in sys.modules:
        del sys.modules["main"]
    module = importlib.import_module("main")
    with TestClient(module.app) as c:
        assert c.post('/api/auth/register',json={'username':'qaowner','password':'DemoPassword123!','setup_token':'test-only-setup-token-1234567890123'}).status_code == 201
        assert c.post('/api/auth/login',json={'username':'qaowner','password':'DemoPassword123!'}).status_code == 200
        yield c


def create(client, title="First task", workspace="Acme Studio", **kwargs):
    return client.post("/api/items", json={"title": title, "workspace": workspace, **kwargs})

def test_health(client):
    assert client.get("/api/health").json()["ok"] is True

def test_empty_lists(client):
    assert client.get("/api/items").json() == []
    assert client.get("/api/summary").json() == []

def test_create_read_update_delete(client):
    r = create(client)
    assert r.status_code == 201
    item = r.json()
    assert item["status"] == "Backlog"
    item_id = item["id"]
    assert client.get(f"/api/items/{item_id}").json()["title"] == "First task"
    assert client.patch(f"/api/items/{item_id}", params={"status": "Review"}).json()["status"] == "Review"
    changed = client.put(f"/api/items/{item_id}", json={"title": "Edited task", "priority": "Urgent"})
    assert changed.status_code == 200
    assert changed.json()["title"] == "Edited task"
    assert changed.json()["priority"] == "Urgent"
    assert client.delete(f"/api/items/{item_id}").status_code == 204
    assert client.get(f"/api/items/{item_id}").status_code == 404

def test_workspace_isolation_filters_and_summary(client):
    create(client, "Design", "Studio", status="Done")
    create(client, "Backend", "Engineering", assignee="Ada")
    create(client, "UI Review", "Studio", status="Review")
    assert len(client.get("/api/items", params={"workspace": "Studio"}).json()) == 2
    assert len(client.get("/api/items", params={"status": "Done"}).json()) == 1
    assert len(client.get("/api/items", params={"search": "Ada"}).json()) == 1
    assert sum(r["value"] for r in client.get("/api/summary", params={"workspace": "Studio"}).json()) == 2
    assert len(client.get("/api/items", params={"limit": 1}).json()) == 1

def test_rejects_invalid_input(client):
    assert create(client, title="  ").status_code == 422
    assert create(client, priority="Critical").status_code == 422
    assert create(client, title="x" * 201).status_code == 422
    assert client.get("/api/items", params={"limit": 1000}).status_code == 422
    assert client.delete("/api/items/999").status_code == 404
    assert client.put("/api/items/999", json={"title": "Nope"}).status_code == 404

def test_escaped_search(client):
    create(client, "Make 100% progress")
    create(client, "Ordinary")
    assert len(client.get("/api/items", params={"search": "%"}).json()) == 1


# v0.3 regression tests
def test_task_activity_trail(client):
    item = client.post('/api/items',json={'workspace':'Portfolio QA','title':'Review PR'}).json()
    assert client.patch(f"/api/items/{item['id']}?status=Done").status_code==200
    assert client.put(f"/api/items/{item['id']}",json={'title':'Merged PR'}).status_code==200
    assert client.delete(f"/api/items/{item['id']}").status_code==204
    events = client.get('/api/activity',params={'workspace':'Portfolio QA'}).json()
    assert [e['action'] for e in events[:4]]==['deleted','edited','status_changed','created']
    assert client.get('/api/activity',params={'limit':0}).status_code==422



def test_v05_secure_bootstrap(client):
    from fastapi.testclient import TestClient
    with TestClient(client.app) as anonymous:
        assert anonymous.get('/api/items').status_code==401
        assert anonymous.post('/api/auth/register',json={'username':'intruder','password':'BadPassword123!','setup_token':'wrong'}).status_code==403
    assert client.get('/api/auth/me').status_code==200


def test_v05_task_comments_and_board(client):
    task=create(client,title='API review',workspace='Engineering').json()
    ident=task['id']
    assert client.post(f'/api/items/{ident}/comments',json={'author':'Reviewer','body':'Needs integration coverage'}).status_code==201
    assert client.post(f'/api/items/{ident}/comments',json={'author':'','body':' '}).status_code==422
    assert client.get(f'/api/items/{ident}/comments').json()[0]['author']=='Reviewer'
    board=client.get('/api/board',params={'workspace':'Engineering'}).json()
    assert sum(col['count'] for col in board['columns'])==1
    assert client.get('/api/items/999999/comments').status_code==404

# v0.6 shared security regression checks
def test_authenticated_mutation_audit_and_cross_site_guard(client):
    assert client.get("/api/auth/audit",params={"limit":201}).status_code==422
    created = client.post("/api/items",json={"workspace":"Audit QA","title":"Check audit trail"})
    assert created.status_code==201
    records = client.get("/api/auth/audit").json()
    assert any(row["method"]=="POST" and row["path"]=="/api/items"
               and row["status_code"]==201 for row in records)
    assert not any("password" in str(row).lower() or "setup_token" in str(row).lower() for row in records)
    blocked=client.post("/api/items",json={"title":"Blocked request","workspace":"Audit QA"},
                        headers={"sec-fetch-site":"cross-site"})
    assert blocked.status_code==403

def test_workspace_insights_track_completion_and_overdue(client):
    create(client, 'Overdue work', 'Metrics Studio', due_date='2020-01-01', status='In Progress', priority='High')
    create(client, 'Completed work', 'Metrics Studio', due_date='2020-01-01', status='Done', priority='Urgent')
    create(client, 'Other workspace', 'Other Studio', due_date='2020-01-01')
    stats = client.get('/api/insights', params={'workspace':'Metrics Studio'})
    assert stats.status_code == 200
    data=stats.json()
    assert data['total_tasks']==2
    assert data['completed_tasks']==1
    assert data['overdue_tasks']==1
    assert data['completion_percent']==50.0
    assert sum(x['tasks'] for x in data['by_priority'])==2
    assert client.get('/api/insights',params={'workspace':'missing'}).json()['completion_percent']==0



def test_due_date_must_be_canonical_and_real(client):
    assert create(client, title='Valid date',due_date='2032-02-29').status_code==201
    for value in ('2031-02-29','2030-02-30','2030-1-1','2030-01-01T00:00','not-a-date'):
        assert create(client,title='Invalid date',due_date=value).status_code==422
    item=create(client,title='Edit date',due_date='').json()
    assert client.put(f"/api/items/{item['id']}",json={'due_date':'2030-02-30'}).status_code==422
    assert client.put(f"/api/items/{item['id']}",json={'due_date':'2030-12-01'}).status_code==200


def test_repeated_status_transition_is_idempotent_in_activity(client):
    item=create(client,title='No-op status',workspace='Idempotency QA').json()
    assert client.patch(f"/api/items/{item['id']}",params={'status':'Review'}).status_code==200
    assert client.patch(f"/api/items/{item['id']}",params={'status':'Review'}).status_code==200
    activity=client.get('/api/activity',params={'workspace':'Idempotency QA'}).json()
    assert [a['action'] for a in activity].count('status_changed')==1


def test_workspace_review_focus_and_counts(client):
    create(client,'Urgent task','Review QA',priority='Urgent',due_date='2020-01-01')
    create(client,'Finished','Review QA',status='Done')
    create(client,'Outside','Other QA',priority='Urgent')
    r=client.get('/api/workspace-review',params={'workspace':'Review QA'}).json()
    assert (r['total'],r['outstanding'],r['unassigned'],r['overdue'])==(2,1,1,1)
    assert [x['title'] for x in r['focus']]==['Urgent task']
    assert r['read_only']
