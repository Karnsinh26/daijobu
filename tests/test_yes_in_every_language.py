"""Eval of 27 December: "明天上午11点吗？" "对，确认" was answered with the same question again."""
import pytest
from app.agent import BUT_NO, SAID_YES
from app.booking import parse_time
from tests.test_never_silent import make

CALLS = [("请问是陈静，牙科检查，明天（12月28日）上午11点吗？", "对，确认"), ("陳静様、歯科検診、明日12月28日の11時でよろしいですか？", "はい、お願いします"), ("María, revisión, mañana 28 de diciembre a las 11:00. ¿Correcto?", "Sí, correcto"),
         ("María, revisión, el 28 de diciembre a las 11. ¿Correcto?", "Sí"), ("Yasmine, contrôle, demain 28 décembre à 11h. Est-ce correct ?", "Oui, je confirme"), ("Anna, Kontrolle, morgen, 28. Dezember um 11 Uhr. Stimmt das?", "Ja, genau"),
         ("Анна, осмотр, завтра 28 декабря в 11:00. Всё верно?", "Да, верно"), ("Ana, consulta, amanhã 28 de dezembro às 11h. Está certo?", "Sim"), ("Anna, controllo, domani 28 dicembre alle 11. Giusto?", "Sì, esatto"),
         ("김민, 치과 검진, 내일 12월 28일 오전 11시 맞나요?", "네, 맞아요"), ("Ali, kontrol, yarın 28 Aralık saat 11:00. Doğru mu?", "Evet"), ("Budi, pemeriksaan, besok 28 Desember pukul 11.00. Benar?", "Ya, benar"),
         ("Jan, controle, morgen 28 december om 11 uur. Klopt dat?", "Ja, klopt"), ("Jan, kontrola, jutro 28 grudnia o 11:00. Zgadza się?", "Tak"), ("คุณสมชาย ตรวจฟัน พรุ่งนี้ 28 ธันวาคม เวลา 11:00 น. ถูกต้องไหมคะ", "ใช่ค่ะ"),
         ("ರವಿ, ದಂತ ತಪಾಸಣೆ, ನಾಳೆ 28 ಡಿಸೆಂಬರ್ ಬೆಳಿಗ್ಗೆ 11 ಗಂಟೆಗೆ. ಸರಿಯೇ?", "ಹೌದು"), ("രവി, ദന്ത പരിശോധന, നാളെ 28 ഡിസംബർ രാവിലെ 11 മണി. ശരിയാണോ?", "അതെ"),
         ("अमित जी, चेक-अप, कल 28 दिसंबर को सुबह 11 बजे। क्या सब सही है?", "हां"), ("Rahul, check-up, tomorrow at 11 AM. Is everything right?", "Yes please")]


def asked(tmp_path, text, at):
    a, _ = make(tmp_path, {})
    a.turn, a.said = 2, [(1, text)]
    return a._read_back_earlier(parse_time(at))


@pytest.mark.parametrize("question,yes", CALLS)
def test_one_yes_is_enough(tmp_path, question, yes):
    assert asked(tmp_path, question, "11:00") and SAID_YES.search(yes) and not BUT_NO.search(yes)
    assert not asked(tmp_path, question, "15:00") and not asked(tmp_path, question, "11:30")


@pytest.mark.parametrize("offer", ["我们有10点或11点，您要哪个？", "10時か11時はいかがですか？", "¿A las 10 o a las 11?", "Um 10 oder 11 Uhr?", "10:00, 10:30 or 11:00?", "सुबह 10 या 11 बजे?", "À 10h ou 11h ?", "오전 10시 또는 11시?", "At 10 or 11 AM?"])
def test_an_offer_of_two_times_is_not_a_question_about_one(tmp_path, offer):
    assert not asked(tmp_path, offer, "11:00")


@pytest.mark.parametrize("text,at", [("明天下午2点半，对吗？", "14:30"), ("明日の14時半でよろしいですか？", "14:30"), ("내일 오후 2시 반 맞나요?", "14:30"), ("Morgen um 14 Uhr?", "14:00"), ("Demain à 14h30 ?", "14:30")])
def test_afternoon_and_half_hours(tmp_path, text, at):
    assert asked(tmp_path, text, at)
    assert not asked(tmp_path, text, "14:00" if at == "14:30" else "14:30")


@pytest.mark.parametrize("said", ["对，但是换个时间", "はい、でも時間を変えて", "Sí, pero más tarde", "Ja, aber später", "Oui mais plus tard", "네, 하지만 다른 시간", "Да, но позже"])
def test_yes_but_is_not_a_yes(said):
    assert BUT_NO.search(said)
