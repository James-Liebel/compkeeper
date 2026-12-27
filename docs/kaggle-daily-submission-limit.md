# Kaggle daily submission limit reached

Each Kaggle competition sets its own daily submission limit, and the count resets at 00:00 UTC. Once you have used today's slots, Kaggle refuses further submissions until the reset — there is no way to buy or borrow extra slots for the day.

`ck status` shows where you stand before you submit: how many of today's slots are used, how many `ck` can still use (after any slots you keep in reserve with `reserve = N`), and the exact reset time. On the invented demo competition it looks like this:

```text
$ ck status
Competition: example-comp
Submissions today: 3 of 5 used (reserve 1)
Slots ck can use now: 1
Daily count resets at 00:00 UTC (2026-12-28 00:00 UTC), in 21h 00m
```

If you have no slots left, wait for the 00:00 UTC reset; `ck submit` re-checks the limit live right before sending, so it will not burn a submission Kaggle would refuse. See the [README](../README.md) for the other commands.
