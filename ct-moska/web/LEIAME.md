# Torneio Interno CT Moska – site no Firebase

Endereço: https://torneio-interno-ct-moska.web.app

## No console do Firebase (uma vez)
1. Authentication > Método de login > ativar **Anônimo**.
2. Firestore Database criado (southamerica-east1, modo de produção).
3. Firestore > Dados > Iniciar coleção `config`, documento `senha`, campo `valor` (string) = senha dos organizadores.

## Publicar (dentro desta pasta)

    npx firebase-tools login
    npx firebase-tools deploy

Quem já fez login na Afrânio com a mesma conta Google pode pular o login.
