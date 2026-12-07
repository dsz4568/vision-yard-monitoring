from django.contrib import admin

from .models import Camera, Event, Gate, GateOpening, LoadingSession, Stand, Visit, Warehouse


class GateInline(admin.TabularInline):
    model = Gate
    extra = 0
    fields = ("name", "kind", "stand")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    inlines = [GateInline]


class CameraInline(admin.TabularInline):
    model = Camera
    extra = 0


@admin.register(Stand)
class StandAdmin(admin.ModelAdmin):
    list_display = ("name", "serial", "warehouse", "online", "last_seen")
    readonly_fields = ("token_hash", "last_seen", "versions")
    inlines = [CameraInline]


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("ts", "kind", "gate", "plate", "trailer_plate")
    list_filter = ("kind", "gate")
    search_fields = ("plate", "trailer_plate", "event_uid")


admin.site.register([Gate, Visit, LoadingSession, GateOpening])
