# Campeonato da Afrânio 2026 – site no Firebase

Endereço: https://afranio-2026.web.app

## Antes de publicar (uma vez, no console do Firebase)
1. Firestore Database criado (southamerica-east1, modo de produção).
2. Authentication > Método de login > **Google** ativado.

## Publicar (no computador, com Node.js instalado)
Dentro desta pasta:

    npx firebase-tools login
    npx firebase-tools deploy

O `deploy` envia o site (pasta `public`) e as regras de segurança (`firestore.rules`).

## Quem pode lançar placar
- O responsável principal está nas regras (`firestore.rules`) e, como hash, no `public/index.html`.
- Ele entra em "Modo organizador" com a conta Google e adiciona/remove os e-mails dos outros organizadores no painel.
- Quem só acompanha não precisa de login.
- Login do Google não funciona dentro do navegador do WhatsApp: abra o link no Chrome ou Safari.
