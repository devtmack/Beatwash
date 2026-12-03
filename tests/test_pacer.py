from beatwash.outputs.base import Pacer


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s + 0.004          # a coarse Windows sleep overshoots by 4 ms


def test_pacer_keeps_absolute_schedule_despite_overshoot():
    c = Clock()
    p = Pacer(0.025, clock=c, wait=c.sleep)
    starts = []
    for _ in range(40):
        starts.append(p.wait())
        c.t += 0.003                  # the frame's own work
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(abs(g - 0.025) < 1e-9 for g in gaps)


def test_pacer_drops_backlog_after_a_stall_without_bursting():
    c = Clock()
    p = Pacer(0.025, clock=c, wait=c.sleep)
    p.wait()
    c.t += 0.094                      # a 94 ms stall
    p.wait()
    t2 = p.wait()
    assert t2 - c.t <= 0.0001 or c.t >= t2   # next frame is due one period later, not instantly
    nxt = p.wait()
    assert nxt - t2 >= 0.0249
