from app.core.ids import new_object_id, new_uuid7


def test_identifiers_are_unique_and_uuid7_is_ordered():
    values = [new_uuid7() for _ in range(1000)]
    assert values == sorted(values)
    assert len(set(values)) == len(values)
    assert all(value.version == 7 for value in values)
    assert len(new_object_id()) == 32
