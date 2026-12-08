"""Dérive des données : PSI entre les commandes d'entraînement et les plus récentes (ADR-0011).

Le PSI (Population Stability Index) compare la répartition d'une variable entre deux
échantillons. Seuils usuels : moins de 0,1, stable ; de 0,1 à 0,25, dérive modérée ;
plus de 0,25, dérive forte (le modèle apprend sur des commandes qui ne ressemblent plus
à celles qu'il prédit).

Avec les commandes de l'ERP, le jeu de test est fait des commandes les plus récentes
(`ChronologicalTrainTestSplitter`) : comparer entraînement et test mesure bien ce qui a
changé récemment.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from .order_feature import FEATURE_COLUMNS

STRONG_DRIFT = 0.25
# Évite log(0) quand une modalité est absente d'un des deux échantillons.
EPSILON = 1e-6


def population_stability_index(reference: pd.Series, current: pd.Series, bins: int = 10) -> float:
    """PSI de `current` par rapport à `reference`.

    Variable catégorielle ou à peu de valeurs (heure, jour, 0/1) : une case par valeur.
    Variable continue : `bins` cases aux quantiles de `reference`.
    """
    reference, current = reference.dropna(), current.dropna()
    if reference.empty or current.empty:
        return 0.0
    if not is_numeric_dtype(reference) or reference.nunique() <= bins:
        expected, actual = reference.value_counts(normalize=True).align(
            current.value_counts(normalize=True), fill_value=0
        )
        expected, actual = expected.to_numpy(float), actual.to_numpy(float)
    else:
        edges = np.unique(np.quantile(reference, np.linspace(0, 1, bins + 1)))
        edges[0], edges[-1] = -np.inf, np.inf
        expected = np.histogram(reference, edges)[0] / len(reference)
        actual = np.histogram(current, edges)[0] / len(current)
    expected = np.clip(expected, EPSILON, None)
    actual = np.clip(actual, EPSILON, None)
    return float(np.sum((actual - expected) * np.log(actual / expected)))


def data_drift(train: pd.DataFrame, recent: pd.DataFrame) -> dict[str, float]:
    """PSI de chaque variable du modèle, des commandes d'entraînement aux plus récentes."""
    return {
        column: population_stability_index(train[column], recent[column])
        for column in FEATURE_COLUMNS
    }
