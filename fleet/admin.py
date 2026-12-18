from fleet.db import get_pool


def health() -> dict[str, str]:
    return {"status": "UP"}


def reset_fleet() -> dict[str, int]:
    pool = get_pool()
    released = pool.release_all()
    pool.reseed()
    return {"released": released}
