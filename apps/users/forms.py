from django.contrib.auth.forms import UserChangeForm, UserCreationForm

from apps.users.models import User


class LedgerCoreUserCreationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "is_active", "is_staff", "is_superuser")


class LedgerCoreUserChangeForm(UserChangeForm):
    class Meta:
        model = User
        fields = "__all__"