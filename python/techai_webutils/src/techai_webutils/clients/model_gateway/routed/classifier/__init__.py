"""Route classifiers: choose the task class (route) of a request.

A route marked ``step_bound`` is never classified: ``StepBoundClassifier`` plans its step
under it and ``route_classifier_from_config`` applies that over any kind. This is a
rule about the step; an admin's model pin (``RoutingPolicy.pins``) is a different thing,
it names a model and skips the plan.
"""

from techai_webutils.clients.model_gateway.routed.classifier.builder import (
    RouteClassifierKind,
    route_classifier_from_config,
)

__all__ = ["RouteClassifierKind", "route_classifier_from_config"]
