"""The Collections / Offers seed shipped for fresh deployments stays valid against the code."""
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O
from cms.seed_voice_platform import _fixture


def test_fixture_agents_and_campaigns_are_consistent():
    fx = _fixture()
    agents = {(a["kind"], a["name"]): a for a in fx["agents"]}
    assert agents and fx["campaigns"]
    for a in fx["agents"]:
        templates = O.TEMPLATES if a["kind"] == "OFFERS" else C.TEMPLATES
        assert a["template"] in templates, a["name"]
        assert isinstance(a["config"], dict) and a["config"]
    for c in fx["campaigns"]:
        assert (c["kind"], c["agent"]) in agents, c["name"]       # every campaign has its agent in the seed
        if c["kind"] == "OFFERS":
            assert c["offer_type"] in O.OFFER_TYPES and c["offer_program"]
