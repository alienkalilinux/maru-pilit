import os
import calendar
from datetime import datetime, date
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash

import database as db

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "change-me-in-production")


@app.template_filter("format_date")
def format_date_filter(date_str, time_str):
    WEEKDAYS_RU = {
        "Mon": "Пн", "Tue": "Вт", "Wed": "Ср",
        "Thu": "Чт", "Fri": "Пт", "Sat": "Сб", "Sun": "Вс",
    }
    MONTHS_RU = {
        1: "Января", 2: "Февраля", 3: "Марта", 4: "Апреля",
        5: "Мая", 6: "Июня", 7: "Июля", 8: "Августа",
        9: "Сентября", 10: "Октября", 11: "Ноября", 12: "Декабря",
    }
    dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    weekday = WEEKDAYS_RU[dt.strftime("%a")]
    month = MONTHS_RU[dt.month]
    return f"{weekday}, {dt.day} {month} в {dt.strftime('%H:%M')}"


def get_month_calendar(year: int, month: int):
    """Возвращает данные календаря для месяца с записями."""
    appointments = db.get_all_appointments_sync()
    cal = calendar.monthcalendar(year, month)
    month_name = calendar.month_name[month]

    # Группируем записи по датам
    apps_by_date = {}
    for a in appointments:
        try:
            dt = datetime.strptime(a["appointment_date"], "%Y-%m-%d")
            key = dt.strftime("%Y-%m-%d")
            if key not in apps_by_date:
                apps_by_date[key] = []
            apps_by_date[key].append(a)
        except Exception:
            continue

    weeks = []
    for week in cal:
        week_days = []
        for day in week:
            if day == 0:
                week_days.append(None)
            else:
                d = date(year, month, day)
                key = d.strftime("%Y-%m-%d")
                day_apps = apps_by_date.get(key, [])
                week_days.append({
                    "day": day,
                    "date": key,
                    "is_today": d == date.today(),
                    "is_past": d < date.today(),
                    "appointments": day_apps,
                    "count": len(day_apps),
                })
        weeks.append(week_days)

    return {
        "year": year,
        "month": month,
        "month_name": month_name,
        "weeks": weeks,
    }


@app.route("/")
def index():
    today = date.today()
    return redirect(url_for("calendar_view", year=today.year, month=today.month))


@app.route("/calendar")
def calendar_redirect():
    today = date.today()
    return redirect(url_for("calendar_view", year=today.year, month=today.month))


@app.route("/calendar/<int:year>/<int:month>")
def calendar_view(year: int, month: int):
    cal_data = get_month_calendar(year, month)
    # Навигация между месяцами
    if month == 1:
        prev_year, prev_month = year - 1, 12
    else:
        prev_year, prev_month = year, month - 1
    if month == 12:
        next_year, next_month = year + 1, 1
    else:
        next_year, next_month = year, month + 1
    return render_template(
        "calendar.html",
        cal=cal_data,
        prev_year=prev_year,
        prev_month=prev_month,
        next_year=next_year,
        next_month=next_month,
    )


@app.route("/api/appointments")
def api_appointments():
    appointments = db.get_all_appointments_sync()
    events = []
    for a in appointments:
        status = a.get("status", "pending")
        color = {
            "pending": "#ffb300",
            "confirmed": "#00c853",
            "cancelled": "#d50000",
        }.get(status, "#78909c")
        events.append({
            "id": str(a["id"]),
            "title": a.get("service_name") or a.get("custom_service_text") or "Запись",
            "start": f"{a['appointment_date']}T{a['appointment_time']}:00",
            "color": color,
            "url": url_for("appointment_detail", appointment_id=a["id"]),
        })
    return jsonify(events)


@app.route("/appointment/<int:appointment_id>")
def appointment_detail(appointment_id):
    ap = db.get_appointment_sync(appointment_id)
    if not ap:
        flash("Запись не найдена", "error")
        return redirect(url_for("index"))
    return render_template("appointment_detail.html", ap=ap)


@app.route("/appointment/<int:appointment_id>/comment", methods=["POST"])
def appointment_comment(appointment_id):
    comment = request.form.get("comment", "").strip()
    if not comment:
        flash("Комментарий не может быть пустым", "error")
        return redirect(url_for("appointment_detail", appointment_id=appointment_id))
    db.add_admin_comment_sync(appointment_id, comment)
    flash("Комментарий добавлен", "success")
    return redirect(url_for("appointment_detail", appointment_id=appointment_id))


@app.route("/appointment/<int:appointment_id>/status", methods=["POST"])
def appointment_status(appointment_id):
    status = request.form.get("status")
    if status not in ("pending", "confirmed", "cancelled"):
        flash("Неверный статус", "error")
        return redirect(url_for("appointment_detail", appointment_id=appointment_id))
    db.update_appointment_status_sync(appointment_id, status)
    flash(f"Статус изменён", "success")
    return redirect(url_for("appointment_detail", appointment_id=appointment_id))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)