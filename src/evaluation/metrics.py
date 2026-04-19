""" This module defines the PRStats dataclass and the update_stats function
    for calculating precision and recall metrics."""

from dataclasses import dataclass

# The PRStats dataclass holds the counts of true positives, false positives, false negatives, and true negatives.
@dataclass
class PRStats:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    def precision(self) -> float:
        den = self.tp + self.fp
        return self.tp / den if den else 0.0

    def recall(self) -> float:
        den = self.tp + self.fn
        return self.tp / den if den else 0.0

# The update_stats function updates the PRStats counts based on the true and predicted failure statuses.
def update_stats(stats: PRStats, y_true_fail: bool, y_pred_fail: bool) -> None:
    if y_true_fail and y_pred_fail:
        stats.tp += 1
    elif (not y_true_fail) and y_pred_fail:
        stats.fp += 1
    elif y_true_fail and (not y_pred_fail):
        stats.fn += 1
    else:
        stats.tn += 1
