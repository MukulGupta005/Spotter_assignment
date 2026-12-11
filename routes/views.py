import json

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .services import ApiError, load_stations, plan_trip


def index(request):
    """Demo page: enter start/finish, see the route on a map with fuel stops."""
    return render(request, "routes/index.html")


def health(request):
    try:
        count = len(load_stations())
    except Exception as exc:
        return JsonResponse({"status": "error", "detail": str(exc)}, status=500)
    return JsonResponse({
        "status": "ok",
        "stations_loaded": count,
        "max_range_miles": settings.MAX_RANGE_MILES,
        "mpg": settings.MPG,
    })


@csrf_exempt
@require_http_methods(["GET", "POST"])
def route(request):
    """POST /api/v1/route/  {"start": "Dallas, TX", "finish": "Chicago, IL"}
    GET  /api/v1/route/?start=Dallas,TX&finish=Chicago,IL
    start/finish also accept {"lat": .., "lon": ..} or [lon, lat] (POST).
    """
    try:
        if request.method == "POST":
            try:
                body = json.loads(request.body or b"{}")
            except json.JSONDecodeError:
                raise ApiError("Request body must be valid JSON.")
            if not isinstance(body, dict):
                raise ApiError("Request body must be a JSON object.")
            start, finish = body.get("start"), body.get("finish")
        else:
            start, finish = request.GET.get("start"), request.GET.get("finish")
        if start is None or finish is None or start == "" or finish == "":
            raise ApiError("Provide both 'start' and 'finish' (place names or lat/lon).")
        result = plan_trip(start, finish)
        return JsonResponse(result)
    except ApiError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception as exc:  # pragma: no cover
        return JsonResponse({"error": f"Unexpected error: {exc}"}, status=500)
