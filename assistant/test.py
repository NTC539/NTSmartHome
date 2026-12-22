from vkaudiotoken import get_kate_token

login = "+79817235131"  # ваш логин VK (телефон)
password = "Tc598274tl"

token, user_agent = get_kate_token(login, password)
print("Токен:", token)
print("User-Agent:", user_agent)