from fastapi.testclient import TestClient
from app.api import app
from app.auth import create_access_token
from types import SimpleNamespace
from langchain_core.messages import AIMessage

#软件测试，大道至简
#把需要花费真实操作的功能换掉，然后总的测试接口的功能


client = TestClient(app)



def test_chat_requires_token():
    response = client.post(
        "/chat/stream",
        json = {
            "message":"你好",
            "session_id":"00000000-0000-4000-8000-000000000001",
        },
    )


    assert response.status_code==401


def test_chat_rejects_non_owner(monkeypatch):
    test_session_id = "00000000-0000-4000-8000-000000000001"
    test_user_id =  "00000000-0000-4000-8000-000000000002"
    token = create_access_token(test_user_id)

    def fake_user_owns_session(session_id,user_id):
        assert session_id == test_session_id
        assert user_id == test_user_id
        return False

    monkeypatch.setattr(
        "app.api.user_owns_session",
        fake_user_owns_session,
    )

    response = client.post(
        "/chat/stream",
        json = {"message":"你好","session_id":test_session_id},
        headers = {"Authorization":f"Bearer {token}"}
    )

    assert response.status_code == 404




def test_chat_allows_owner(monkeypatch):
    test_session_id = "00000000-0000-4000-8000-000000000001"
    test_user_id = "00000000-0000-4000-8000-000000000002"
    token = create_access_token(test_user_id)

    def fake_user_owns_session(session_id,user_id):
        return session_id == test_session_id and user_id == test_user_id

    def fake_get_session(session_id):
        return {"file_path":"data/uoloads/test.csv","messages":[]}

    def fake_invoke(payload):
        return {"answer":"测试回复。"}
    def ignore_write(*args,**kwargs):
        pass

    monkeypatch.setattr("app.api.user_owns_session",fake_user_owns_session)
    monkeypatch.setattr("app.api.get_session",fake_get_session)
    monkeypatch.setattr("app.api.get_session_ttl", lambda session_id: 3600)
    monkeypatch.setattr("app.api.save_agent_turn", ignore_write)
    monkeypatch.setattr("app.api.save_session", ignore_write)
    monkeypatch.setattr("app.api.workflow", SimpleNamespace(invoke=fake_invoke))


    response = client.post(
        "/chat",
        json = {"message":"你好","session_id":test_session_id},
        headers={"Authorization":f"Bearer {token}"}

    )


    assert response.status_code == 200
    assert response.json()["answer"] == "测试回复。"










    
    