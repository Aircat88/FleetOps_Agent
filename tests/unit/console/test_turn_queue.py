import pytest

from fleetops.console.turn_queue import TurnQueue


def test_fifo_remove_and_close_are_process_local():
    queue = TurnQueue()
    first = queue.enqueue("first")
    queue.enqueue("second")
    third = queue.enqueue("third")

    assert queue.remove(2).text == "second"
    assert queue.pop() == first
    assert queue.close() == (third,)
    assert queue.items == ()
    with pytest.raises(RuntimeError, match="closed"):
        queue.enqueue("later")


def test_remove_rejects_invalid_positions_without_mutation():
    queue = TurnQueue()
    queue.enqueue("one")
    assert queue.remove(0) is None
    assert queue.remove(2) is None
    assert [item.text for item in queue.items] == ["one"]
