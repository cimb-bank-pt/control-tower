"""Small API helpers for tests: act as a demo user or a pipeline service account."""

USERS = {
    "admin": "admin@demo.local",
    "admin2": "admin2@demo.local",
    "owner": "ivy.owner@demo.local",
    "approver": "ian.approver@demo.local",
    "gov": "gina.gov@demo.local",
    "dev": "dan.dev@demo.local",
    "dev2": "deb.dev@demo.local",
    "arch": "sara.arch@demo.local",
    "pe": "paul.platform@demo.local",
    "quality": "quinn.quality@demo.local",
    "lead": "tara.lead@demo.local",
    "security": "sam.security@demo.local",
    "dpo": "dina.dpo@demo.local",
    "finance": "fiona.finance@demo.local",
}

BUILD_SA = "build@ci.iam.gserviceaccount.com"
STAGING_SA = "deploy-staging@ci.iam.gserviceaccount.com"
PROD_SA = "deploy-prod@ci.iam.gserviceaccount.com"
EVAL_SA = "ct-eval@ci.iam.gserviceaccount.com"
SANITY_SA = "ct-sanity@ci.iam.gserviceaccount.com"
IAC_SA = "ct-iac@ci.iam.gserviceaccount.com"


class Api:
    def __init__(self, client):
        self.c = client

    def _h(self, who: str) -> dict:
        return {"X-CT-Dev-User": USERS[who], "X-CT-Client": "web"}

    def get(self, who, path, **kw):
        return self.c.get(path, headers=self._h(who), **kw)

    def post(self, who, path, json=None, **kw):
        return self.c.post(path, headers=self._h(who), json=json, **kw)

    def put(self, who, path, json=None, **kw):
        return self.c.put(path, headers=self._h(who), json=json, **kw)

    def patch(self, who, path, json=None):
        return self.c.patch(path, headers=self._h(who), json=json)

    def delete(self, who, path):
        return self.c.delete(path, headers=self._h(who))

    def machine(self, sa, path, json=None, **headers):
        return self.c.post(path, headers={"X-CT-Dev-Machine": sa, **headers}, json=json)

    def machine_get(self, sa, path):
        return self.c.get(path, headers={"X-CT-Dev-Machine": sa})

    def act(self, who, ticket, action, stage=None, **kw):
        stage = stage or ticket["current_stage"]
        body = {"stage": stage, "action": action, "expected_stage": stage, **kw}
        return self.post(who, f"/api/v1/tickets/{ticket['ticket_id']}/actions", body)

    def ref(self, who="owner"):
        return self.get(who, "/api/v1/reference").json()

    def user_id(self, key):
        for u in self.get("admin", "/api/v1/admin/users").json():
            if u["email"] == USERS[key]:
                return u["user_id"]
        raise KeyError(key)


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json()
