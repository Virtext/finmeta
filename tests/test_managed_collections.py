"""N3: Finmeta only modifies Jellyfin collections it created / was handed."""
from unittest.mock import MagicMock

import pytest

from finmeta.engine import managed_collections
from finmeta.engine.executor import CollectionNotManaged, _apply_api_action
from finmeta.engine.plan import ApiAction


def _jf(existing_id=None, members=()):
    jf = MagicMock()
    jf.get_collection_by_name.return_value = (
        MagicMock(id=existing_id) if existing_id else None)
    jf.get_items.return_value = [MagicMock(id=m) for m in members]
    jf.create_collection.return_value = {"Id": "new1"}
    return jf


@pytest.mark.parametrize("action", ["sync", "create"])
@pytest.mark.parametrize("add_ids", [[], ["m1"]])
def test_unmanaged_same_name_collection_is_never_touched(action, add_ids):
    jf = _jf("theirs", members=["x"])
    a = ApiAction(action=action, kind="collection", name="Christmas",
                  add_ids=add_ids, remove_ids=["x"] if action == "create" else [])
    managed: set = set()
    with pytest.raises(CollectionNotManaged):
        _apply_api_action(a, jf, managed)
    jf.delete_collection.assert_not_called()
    jf.remove_from_collection.assert_not_called()
    jf.add_to_collection.assert_not_called()
    jf.create_collection.assert_not_called()
    assert managed == set()


def test_create_records_new_id_and_delete_forgets_it():
    managed: set = set()
    _apply_api_action(ApiAction(action="sync", kind="collection", name="H", add_ids=["m"]),
                      _jf(None), managed)
    assert managed == {"new1"}
    _apply_api_action(ApiAction(action="sync", kind="collection", name="H", add_ids=[]),
                      _jf("new1"), managed)
    assert managed == set()


def test_store_roundtrip_and_merge(tmp_path):
    assert managed_collections.load(tmp_path) == set()
    managed_collections.update(tmp_path, add=["a", "b"])
    managed_collections.update(tmp_path, add=["c"], remove=["a"])
    assert managed_collections.load(tmp_path) == {"b", "c"}
