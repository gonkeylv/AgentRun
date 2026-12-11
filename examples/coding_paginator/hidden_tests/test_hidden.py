import pytest
from paginator import paginate


def test_middle_and_tail_pages() -> None:
    assert paginate([10, 20, 30, 40, 50], page=2, page_size=2) == [30, 40]
    assert paginate([10, 20, 30, 40, 50], page=3, page_size=2) == [50]
    assert paginate([10, 20], page=5, page_size=2) == []


def test_invalid_arguments() -> None:
    with pytest.raises(ValueError):
        paginate([1, 2], page=0, page_size=2)
    with pytest.raises(ValueError):
        paginate([1, 2], page=1, page_size=0)
