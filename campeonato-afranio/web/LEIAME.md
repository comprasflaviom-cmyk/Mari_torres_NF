# Campeonato da Afrânio 2026 – site no Firebase

Endereço: https://afranio-2026.web.app

## 1. No console do Firebase (uma vez)
1. Authentication > Método de login > ativar **Anônimo**.
2. Firestore Database criado (southamerica-east1, modo de produção).
3. Firestore > Dados > **Iniciar coleção**:
   - ID da coleção: `config`
   - ID do documento: `senha`
   - Campo: `valor` · tipo string · valor: a senha dos organizadores

Para trocar a senha depois, edite esse campo. Quem usava a antiga perde o acesso na hora.

## 2. Publicar (no computador, com Node.js instalado)
Dentro desta pasta:

    npx firebase-tools login
    npx firebase-tools deploy

O `deploy` envia o site (pasta `public`) e as regras de segurança (`firestore.rules`).
Mudou algo no site? Rode o `deploy` de novo.
